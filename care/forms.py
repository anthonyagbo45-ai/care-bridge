from django import forms
from django.db.models import Q
from django.utils import timezone

from accounts.availability import effective_availability
from accounts.models import LocumLink, User

from .models import Case, Response
from .services import CASE_FIELDS, RESPONSE_FIELDS


class DoctorChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, user):
        name = user.get_full_name() or user.email
        if user.registration_number:
            name = f"{name} · {user.registration_number}"
        effective = getattr(user, "effective_availability", None) or effective_availability(user)
        name = f"{name} — {effective.label}"
        return name


class CaseForm(forms.ModelForm):
    doctor = DoctorChoiceField(queryset=User.objects.none(), label="Hired locum doctor")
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
        fields = ("doctor",) + CASE_FIELDS
        widgets = {
            "presenting_complaint": forms.Textarea(attrs={"rows": 4}),
            "history": forms.Textarea(attrs={"rows": 3}),
            "allergies": forms.Textarea(attrs={"rows": 2}),
            "medications": forms.Textarea(attrs={"rows": 2}),
        }
        labels = {
            "age_years": "Age in years",
            "patient_reference": "Hospital case reference (optional)",
            "systolic_bp": "Systolic blood pressure (mmHg)",
            "diastolic_bp": "Diastolic blood pressure (mmHg)",
            "pulse_bpm": "Pulse (beats/min)",
            "respiratory_rate": "Respiratory rate (breaths/min)",
            "temperature_c": "Temperature (°C)",
            "spo2_percent": "Oxygen saturation (%)",
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.doctor_availability = {}
        if user.role == User.Role.STAFF and user.hospital_id:
            self.fields["doctor"].queryset = (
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
            # For the off-duty acknowledgement / busy warning in the
            # template. The service re-checks at submit time regardless.
            self.doctor_availability = {}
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
        widget=forms.PasswordInput(render_value=False),
        strip=False,
    )

    class Meta:
        model = Response
        fields = RESPONSE_FIELDS
        widgets = {
            field: forms.Textarea(
                attrs={"rows": 4 if field in ("assessment", "recommendations") else 2}
            )
            for field in RESPONSE_FIELDS
        }


class ReportUploadForm(forms.Form):
    report = forms.FileField(label="PDF, JPEG or PNG report (up to 5 MiB)")


class CorrectionForm(forms.Form):
    reason = forms.CharField(
        max_length=2000,
        label="Why is this correction needed?",
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    correction = forms.CharField(
        max_length=4000,
        label="Correction",
        help_text=(
            "State clearly what changes. Your original response stays on record "
            "and the hospital must acknowledge the correction."
        ),
        widget=forms.Textarea(attrs={"rows": 4}),
    )
    attestation = forms.BooleanField(label="I confirm this correction is accurate and complete.")
    current_password = forms.CharField(
        label="Confirm your current password",
        widget=forms.PasswordInput(render_value=False),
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
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    confirmed = forms.BooleanField(
        label=(
            "I confirm the patient or representative withdrew consent for sharing "
            "this case with the doctor. This immediately ends the doctor's access "
            "and cannot be undone in this app."
        )
    )
