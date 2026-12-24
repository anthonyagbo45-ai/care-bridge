from django import forms
from django.db.models import Q
from django.utils import timezone

from accounts.availability import effective_availability
from accounts.forms import NO_SPELLCHECK_ATTRS, SPELLCHECK_ATTRS, SPELLCHECK_WORDS_ATTRS
from accounts.models import LocumLink, User

from .models import Case, Response
from .services import CASE_FIELDS, RESPONSE_FIELDS


class DoctorChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, user):
        name = user.get_full_name() or user.email
        if user.specialty_label:
            name = f"{name} · {user.specialty_label}"
        if user.registration_number:
            name = f"{name} · {user.registration_number}"
        effective = getattr(user, "effective_availability", None) or effective_availability(user)
        name = f"{name} — {effective.label}"
        return name


def eligible_doctors(user, exclude_id=None, specialty=None):
    """Linked, verified, licence-current doctors for this hospital."""
    if user.role not in User.HOSPITAL_ROLES or not user.hospital_id:
        return User.objects.none()
    queryset = (
        User.objects.filter(
            Q(doctor_verification_expires_at__isnull=True)
            | Q(doctor_verification_expires_at__gt=timezone.now()),
            role=User.Role.DOCTOR,
            is_active=True,
            doctor_verified=True,
            email_verified_at__isnull=False,
            hospital__isnull=True,
            locum_links__hospital_id=user.hospital_id,
            locum_links__hospital__is_approved=True,
            locum_links__state=LocumLink.State.ACTIVE,
            locum_links__accepted_at__isnull=False,
        )
        .prefetch_related("availability", "on_call_windows")
        .order_by("first_name", "email")
    )
    if exclude_id is not None:
        queryset = queryset.exclude(pk=exclude_id)
    if specialty:
        queryset = queryset.filter(specialty=specialty)
    return queryset


def eligible_bedside_workers(user):
    """Verified, registration-current nurses/CHOs/CHEWs of this facility."""
    if user.role != User.Role.STAFF or not user.hospital_id:
        return User.objects.none()
    return User.objects.filter(
        (
            Q(role=User.Role.NURSE, nurse_verified=True)
            & (
                Q(nurse_verification_expires_at__isnull=True)
                | Q(nurse_verification_expires_at__gt=timezone.now())
            )
        )
        | (
            Q(role__in=User.COMMUNITY_HEALTH_ROLES, chw_verified=True)
            & (
                Q(chw_verification_expires_at__isnull=True)
                | Q(chw_verification_expires_at__gt=timezone.now())
            )
        ),
        hospital_id=user.hospital_id,
        is_active=True,
        email_verified_at__isnull=False,
    ).order_by("first_name", "email")


def eligible_nurses(user):
    """Backward-compatible alias for eligible_bedside_workers."""
    return eligible_bedside_workers(user)


class NurseChoiceField(forms.ModelChoiceField):
    """Bedside care worker picker (nurse, CHO or CHEW)."""

    def label_from_instance(self, user):
        name = user.get_full_name() or user.email
        label = f"{name} · {user.get_role_display()}"
        if user.registration_number:
            label += f" · {user.registration_body} {user.registration_number}"
        return label


class CaseForm(forms.ModelForm):
    doctor = DoctorChoiceField(queryset=User.objects.none(), label="Doctor")
    bedside_nurse = NurseChoiceField(
        queryset=User.objects.none(),
        required=False,
        label="Bedside care worker (optional)",
        help_text=("The nurse, CHO or CHEW with the patient who will communicate with the doctor."),
    )
    consent_confirmed = forms.BooleanField(
        label=(
            "I confirm consent for sharing this case and the written consultation "
            "has been recorded."
        )
    )
    video_consent = forms.BooleanField(
        required=False, label="I confirm consent for a video consultation has been recorded."
    )
    # Required by the service only when the chosen doctor is off duty at
    # submit time; never a hard block on sending.
    off_duty_acknowledged = forms.BooleanField(
        required=False,
        label=("I understand this doctor is off duty and may not respond promptly."),
    )

    class Meta:
        model = Case
        fields = ("doctor", "bedside_nurse") + CASE_FIELDS
        widgets = {
            "patient_name": forms.TextInput(
                attrs={"placeholder": "e.g. Amina Bello", **SPELLCHECK_WORDS_ATTRS}
            ),
            "age_years": forms.NumberInput(
                attrs={"inputmode": "numeric", "placeholder": "e.g. 34", **NO_SPELLCHECK_ATTRS}
            ),
            "patient_reference": forms.TextInput(
                attrs={"placeholder": "e.g. Ward 4, Bed 12", **NO_SPELLCHECK_ATTRS}
            ),
            "presenting_complaint": forms.Textarea(
                attrs={
                    "rows": 4,
                    "placeholder": (
                        "e.g. Fever for 3 days, now vomiting. Please advise on treatment."
                    ),
                    **SPELLCHECK_ATTRS,
                    "data-suggestions": "complaint",
                }
            ),
            "history": forms.Textarea(
                attrs={
                    "rows": 3,
                    "placeholder": "What happened, and what has been done so far?",
                    **SPELLCHECK_ATTRS,
                }
            ),
            "allergies": forms.Textarea(
                attrs={
                    "rows": 2,
                    "placeholder": "e.g. Penicillin — or write None known",
                    **SPELLCHECK_ATTRS,
                    "data-suggestions": "allergies",
                }
            ),
            "medications": forms.Textarea(
                attrs={
                    "rows": 2,
                    "placeholder": "e.g. Paracetamol 1g three times daily",
                    **SPELLCHECK_ATTRS,
                    "data-suggestions": "medications",
                }
            ),
            "systolic_bp": forms.NumberInput(
                attrs={"inputmode": "numeric", "placeholder": "120", **NO_SPELLCHECK_ATTRS}
            ),
            "diastolic_bp": forms.NumberInput(
                attrs={"inputmode": "numeric", "placeholder": "80", **NO_SPELLCHECK_ATTRS}
            ),
            "pulse_bpm": forms.NumberInput(
                attrs={"inputmode": "numeric", "placeholder": "72", **NO_SPELLCHECK_ATTRS}
            ),
            "respiratory_rate": forms.NumberInput(
                attrs={"inputmode": "numeric", "placeholder": "16", **NO_SPELLCHECK_ATTRS}
            ),
            "temperature_c": forms.NumberInput(
                attrs={"inputmode": "decimal", "placeholder": "37.0", **NO_SPELLCHECK_ATTRS}
            ),
            "spo2_percent": forms.NumberInput(
                attrs={"inputmode": "numeric", "placeholder": "98", **NO_SPELLCHECK_ATTRS}
            ),
        }
        labels = {
            "age_years": "Age in years",
            "history": "History (optional)",
            "allergies": "Allergies (optional)",
            "medications": "Current medications (optional)",
            "patient_reference": "Hospital case reference (optional)",
            "systolic_bp": "Systolic blood pressure (mmHg)",
            "diastolic_bp": "Diastolic blood pressure (mmHg)",
            "pulse_bpm": "Pulse (beats/min)",
            "respiratory_rate": "Respiratory rate (breaths/min)",
            "temperature_c": "Temperature (°C)",
            "spo2_percent": "Oxygen saturation (%)",
        }

    def __init__(self, *args, user, specialty=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["urgency"].initial = Case.Urgency.ROUTINE
        # Optional for backward-compatible submissions; defaults to Routine.
        self.fields["urgency"].required = False
        self.fields["urgency"].help_text = (
            "Routine: accept within 4 hours, respond within 24 hours. "
            "Urgent: 30 minutes / 2 hours. Critical: 10 minutes / 30 minutes. "
            "Critical means an immediate threat to life or limb: follow onsite "
            "emergency procedures first — this app does not replace emergency care."
        )
        self.doctor_availability = {}
        if user.role in User.HOSPITAL_ROLES and user.hospital_id:
            self.fields["doctor"].queryset = eligible_doctors(user, specialty=specialty)
            if user.role == User.Role.STAFF:
                self.fields["bedside_nurse"].queryset = eligible_bedside_workers(user)
            else:
                # A bedside worker sending a case is the bedside worker.
                del self.fields["bedside_nurse"]
            # For the off-duty acknowledgement / busy warning in the
            # template. The service re-checks at submit time regardless.
            for doctor in self.fields["doctor"].queryset:
                effective = effective_availability(doctor)
                doctor.effective_availability = effective
                self.doctor_availability[str(doctor.pk)] = {
                    "status": effective.status,
                    "label": effective.label,
                    "note": effective.note,
                }

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("urgency"):
            cleaned["urgency"] = Case.Urgency.ROUTINE
        if cleaned.get("review_mode") == Case.ReviewMode.VIDEO and not cleaned.get("video_consent"):
            self.add_error("video_consent", "Confirm recorded consent before requesting video.")
        return cleaned


class ResponseForm(forms.ModelForm):
    attestation = forms.BooleanField(
        label=(
            "I confirm this is my final written consultation, based on the "
            "information available and its limitations."
        )
    )
    current_password = forms.CharField(
        label="Confirm your current password",
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"autocomplete": "current-password", **NO_SPELLCHECK_ATTRS},
        ),
        strip=False,
    )

    class Meta:
        model = Response
        fields = RESPONSE_FIELDS
        widgets = {
            field: forms.Textarea(
                attrs={
                    "rows": 4 if field in ("assessment", "recommendations") else 2,
                    **SPELLCHECK_ATTRS,
                }
            )
            for field in RESPONSE_FIELDS
        }


class ReportUploadForm(forms.Form):
    report = forms.FileField(
        label="Report file (PDF, JPEG or PNG, up to 5 MB)",
        help_text="A photo or scan of the lab result, X-ray report or chart.",
    )


class CorrectionForm(forms.Form):
    reason = forms.CharField(
        max_length=2000,
        label="Why is this correction needed?",
        widget=forms.Textarea(attrs={"rows": 2, **SPELLCHECK_ATTRS}),
    )
    correction = forms.CharField(
        max_length=4000,
        label="Correction",
        help_text=(
            "State clearly what changes. Your original response stays on record "
            "and the hospital must acknowledge the correction."
        ),
        widget=forms.Textarea(attrs={"rows": 4, **SPELLCHECK_ATTRS}),
    )
    attestation = forms.BooleanField(label="I confirm this correction is accurate and complete.")
    current_password = forms.CharField(
        label="Confirm your current password",
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"autocomplete": "current-password", **NO_SPELLCHECK_ATTRS},
        ),
        strip=False,
    )


class ConsentWithdrawalForm(forms.Form):
    method = forms.ChoiceField(choices=Case.ConsentMethod.choices, label="Withdrawal method")
    party = forms.ChoiceField(choices=Case.ConsentParty.choices, label="Withdrawn by")
    note = forms.CharField(
        max_length=2000,
        required=False,
        label="Reason / note (optional)",
        help_text="The patient does not have to give a reason. Record only what is needed.",
        widget=forms.Textarea(attrs={"rows": 2, **SPELLCHECK_ATTRS}),
    )
    confirmed = forms.BooleanField(
        label=(
            "I confirm the patient or representative withdrew consent for sharing "
            "this case with the doctor. This immediately ends the doctor's access "
            "and cannot be undone in this app."
        )
    )


class UrgencyChangeForm(forms.Form):
    urgency = forms.ChoiceField(choices=Case.Urgency.choices, label="Urgency")


class ReassignForm(forms.Form):
    doctor = DoctorChoiceField(queryset=User.objects.none(), label="Reassign to doctor")
    off_duty_acknowledged = forms.BooleanField(
        required=False,
        label="I understand this doctor is off duty and may not respond promptly.",
    )

    def __init__(self, *args, user, current_doctor_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["doctor"].queryset = eligible_doctors(user, exclude_id=current_doctor_id)


class MessageForm(forms.Form):
    body = forms.CharField(
        max_length=2000,
        label="Message",
        widget=forms.Textarea(
            attrs={
                "rows": 3,
                "placeholder": "Write your update or question for the other side…",
                **SPELLCHECK_ATTRS,
            }
        ),
        help_text=(
            "Part of the clinical record: messages cannot be edited or deleted. "
            "For emergencies follow onsite procedures — do not wait for a reply."
        ),
    )
