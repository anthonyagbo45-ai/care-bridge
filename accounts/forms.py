from django import forms
from django.contrib.auth import password_validation
from django.contrib.auth.forms import AuthenticationForm, UserChangeForm, UserCreationForm
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import DoctorAvailability, Hospital, OnCallWindow, User

# Native browser spellcheck/autocorrect for free text (John's request):
# on for words people write, explicitly off where a "correction" would
# corrupt the value (email, password, registration number, codes).
SPELLCHECK_ATTRS = {
    "spellcheck": "true",
    "autocorrect": "on",
    "autocapitalize": "sentences",
}
SPELLCHECK_WORDS_ATTRS = {**SPELLCHECK_ATTRS, "autocapitalize": "words"}
NO_SPELLCHECK_ATTRS = {
    "spellcheck": "false",
    "autocorrect": "off",
    "autocapitalize": "none",
}


class EmailAuthenticationForm(AuthenticationForm):
    username = forms.EmailField(
        label="Email address",
        widget=forms.EmailInput(
            attrs={
                "autofocus": True,
                "autocomplete": "email",
                "placeholder": "you@example.com",
                **NO_SPELLCHECK_ATTRS,
            }
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["password"].widget.attrs.update(
            {"autocomplete": "current-password", **NO_SPELLCHECK_ATTRS}
        )

    def clean_username(self):
        return self.cleaned_data["username"].strip().lower()

    def confirm_login_allowed(self, user):
        if not user.is_active or not user.email_verified_at:
            raise self.get_invalid_login_error()


class RegistrationForm(forms.Form):
    full_name = forms.CharField(
        max_length=150,
        label="Your full name",
        widget=forms.TextInput(
            attrs={
                "autocomplete": "name",
                "placeholder": "e.g. Amina Bello",
                **SPELLCHECK_WORDS_ATTRS,
            }
        ),
    )
    email = forms.EmailField(
        label="Email address",
        widget=forms.EmailInput(
            attrs={"autocomplete": "email", "placeholder": "you@example.com", **NO_SPELLCHECK_ATTRS}
        ),
        help_text="Use an email you can open now — we will send a link to confirm it.",
    )
    role = forms.ChoiceField(
        choices=User.Role.choices,
        label="I am a",
        widget=forms.RadioSelect(attrs={"class": "role-cards"}),
        help_text="Tap the one that describes you.",
        initial=User.Role.STAFF,
    )
    hospital = forms.ModelChoiceField(
        queryset=Hospital.objects.none(),
        required=False,
        label="Your hospital or facility",
        help_text="Choose your hospital from the list the admin has approved.",
    )
    hospital_name = forms.CharField(
        max_length=160,
        required=False,
        label="Not in the list? Type your hospital name",
        help_text=(
            "Only if your hospital is not in the list above. The admin will check and approve it."
        ),
        widget=forms.TextInput(
            attrs={"placeholder": "e.g. General Hospital, Kano", **SPELLCHECK_WORDS_ATTRS}
        ),
    )
    registration_number = forms.CharField(
        max_length=100,
        required=False,
        label="Professional registration number",
        help_text="The owner verifies it before you can access cases.",
        widget=forms.TextInput(
            attrs={
                "placeholder": "Type the number on your registration card",
                **NO_SPELLCHECK_ATTRS,
            }
        ),
    )
    specialty = forms.ChoiceField(
        choices=[("", "Choose your field / specialty")] + list(User.Specialty.choices),
        required=False,
        label="Field / specialty",
        help_text="Choose the field or specialty you practise in.",
    )
    specialty_detail = forms.CharField(
        max_length=120,
        required=False,
        label="Your specialty (if Other)",
        help_text="Describe your field or specialty.",
        widget=forms.TextInput(attrs={**SPELLCHECK_ATTRS}),
    )
    password1 = forms.CharField(
        label="Password",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password", **NO_SPELLCHECK_ATTRS}),
        help_text=password_validation.password_validators_help_text_html(),
    )
    password2 = forms.CharField(
        label="Confirm password",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password", **NO_SPELLCHECK_ATTRS}),
        help_text="Type the same password again.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The admin puts approved hospitals in this list for everyone to choose.
        self.fields["hospital"].queryset = Hospital.objects.filter(is_approved=True).order_by(
            "name"
        )
        if not self.fields["hospital"].queryset.exists():
            self.fields["hospital"].help_text = (
                "No hospital in the list yet. Type your hospital name below "
                "and the admin will check and approve it."
            )

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()

    def clean(self):
        data = super().clean()
        role = data.get("role")
        typed = (data.get("hospital_name") or "").strip()
        data["hospital_name"] = typed
        if data.get("hospital") and typed:
            self.add_error(
                "hospital_name",
                "Choose your hospital from the list, or type it below — not both.",
            )
        elif role != User.Role.DOCTOR and not data.get("hospital") and not typed:
            self.add_error(
                "hospital",
                "Choose your hospital from the list, or type its name below.",
            )
        if role == User.Role.DOCTOR:
            if not data.get("registration_number"):
                self.add_error("registration_number", "Enter your medical registration number.")
            if not data.get("specialty"):
                self.add_error("specialty", "Choose your field or specialty.")
            elif (
                data["specialty"] == User.Specialty.OTHER
                and not data.get("specialty_detail", "").strip()
            ):
                self.add_error("specialty_detail", "Describe your field or specialty.")
        if role in User.BEDSIDE_ROLES:
            if not data.get("registration_number"):
                body = "NMCN" if role == User.Role.NURSE else "CHPRBN"
                self.add_error("registration_number", f"Enter your {body} registration number.")
        if data.get("password1") and data.get("password2"):
            if data["password1"] != data["password2"]:
                self.add_error("password2", "The passwords do not match.")
            user = User(
                email=data.get("email", ""),
                first_name=data.get("full_name", ""),
                role=role or User.Role.STAFF,
            )
            try:
                password_validation.validate_password(data["password1"], user)
            except ValidationError as exc:
                self.add_error("password1", exc)
        return data

    @transaction.atomic
    def save(self):
        data = self.cleaned_data
        hospital = data.get("hospital")
        typed = (data.get("hospital_name") or "").strip()
        if typed and not hospital:
            # Reuse an existing hospital with this name (approved or waiting
            # for the admin) instead of creating a duplicate. A new typed
            # hospital stays unapproved until the admin approves it.
            hospital = Hospital.objects.filter(name__iexact=typed).first()
            if hospital is None:
                hospital = Hospital.objects.create(name=typed)
        if data["role"] == User.Role.DOCTOR:
            # Doctors are invited by hospitals; they never belong to one.
            # A typed name above is recorded for the admin to approve.
            hospital = None
        is_doctor = data["role"] == User.Role.DOCTOR
        return User.objects.create_user(
            email=data["email"],
            password=data["password1"],
            first_name=data["full_name"],
            role=data["role"],
            hospital=hospital,
            registration_number=data["registration_number"]
            if data["role"] == User.Role.DOCTOR or data["role"] in User.BEDSIDE_ROLES
            else "",
            specialty=data.get("specialty", "") if is_doctor else "",
            specialty_detail=data.get("specialty_detail", "").strip() if is_doctor else "",
        )


class InviteDoctorForm(forms.Form):
    doctor_email = forms.EmailField(
        label="Doctor's exact email address",
        widget=forms.EmailInput(attrs={"autocomplete": "email", **NO_SPELLCHECK_ATTRS}),
        help_text="Use the address of your already hired, verified doctor.",
    )


class AdminUserCreationForm(UserCreationForm):
    class Meta:
        model = User
        fields = ("email", "first_name", "role", "hospital")


class AdminUserChangeForm(UserChangeForm):
    class Meta:
        model = User
        fields = "__all__"

    def clean(self):
        data = super().clean()
        if data.get("doctor_verified"):
            if not data.get("registration_number", "").strip():
                self.add_error("registration_number", "Record the doctor's registration number.")
            if not data.get("verification_reference", "").strip():
                self.add_error(
                    "verification_reference", "Record your independent verification reference."
                )
            expires_at = data.get("doctor_verification_expires_at")
            if not expires_at:
                self.add_error(
                    "doctor_verification_expires_at",
                    "Record when this licence verification expires and must be re-checked.",
                )
            elif expires_at <= timezone.now():
                self.add_error(
                    "doctor_verification_expires_at",
                    "Verification expiry must be in the future for a verified doctor. "
                    "Re-verify the licence, or untick doctor verified.",
                )
        if data.get("nurse_verified"):
            if not data.get("registration_number", "").strip():
                self.add_error(
                    "registration_number", "Record the nurse's NMCN registration number."
                )
            if not data.get("verification_reference", "").strip():
                self.add_error(
                    "verification_reference", "Record your independent verification reference."
                )
            expires_at = data.get("nurse_verification_expires_at")
            if not expires_at:
                self.add_error(
                    "nurse_verification_expires_at",
                    "Record when this registration verification expires and must be re-checked.",
                )
            elif expires_at <= timezone.now():
                self.add_error(
                    "nurse_verification_expires_at",
                    "Verification expiry must be in the future for a verified nurse. "
                    "Re-verify the registration, or untick nurse verified.",
                )
        if data.get("chw_verified"):
            if not data.get("registration_number", "").strip():
                self.add_error(
                    "registration_number", "Record the CHO/CHEW's CHPRBN registration number."
                )
            if not data.get("verification_reference", "").strip():
                self.add_error(
                    "verification_reference", "Record your independent verification reference."
                )
            expires_at = data.get("chw_verification_expires_at")
            if not expires_at:
                self.add_error(
                    "chw_verification_expires_at",
                    "Record when this registration verification expires and must be re-checked.",
                )
            elif expires_at <= timezone.now():
                self.add_error(
                    "chw_verification_expires_at",
                    "Verification expiry must be in the future for a verified CHO/CHEW. "
                    "Re-verify the registration, or untick CHW verified.",
                )
        return data


class MfaCodeForm(forms.Form):
    code = forms.CharField(
        label="Authenticator or recovery code",
        max_length=32,
        widget=forms.TextInput(
            attrs={
                "autofocus": True,
                "autocomplete": "one-time-code",
                "inputmode": "text",
                "autocapitalize": "characters",
                "autocorrect": "off",
                "spellcheck": "false",
            }
        ),
        help_text="Enter the 6-digit code from your authenticator app, or a recovery code.",
    )


class MfaEnrollConfirmForm(forms.Form):
    code = forms.CharField(
        label="6-digit code from your authenticator app",
        max_length=16,
        widget=forms.TextInput(
            attrs={
                "autofocus": True,
                "autocomplete": "one-time-code",
                "inputmode": "numeric",
                "autocorrect": "off",
                "autocapitalize": "none",
                "spellcheck": "false",
            }
        ),
    )


class PasswordConfirmForm(forms.Form):
    password = forms.CharField(
        label="Your current password",
        strip=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"autocomplete": "current-password", **NO_SPELLCHECK_ATTRS},
        ),
    )


class MfaDisableForm(forms.Form):
    password = forms.CharField(
        label="Your current password",
        strip=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"autocomplete": "current-password", **NO_SPELLCHECK_ATTRS},
        ),
    )
    code = forms.CharField(
        label="Authenticator or recovery code",
        max_length=32,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "one-time-code",
                "autocapitalize": "characters",
                "autocorrect": "off",
                "spellcheck": "false",
            }
        ),
    )


class PasswordResetRequestForm(forms.Form):
    email = forms.EmailField(
        label="Email address",
        widget=forms.EmailInput(attrs={"autocomplete": "email", **NO_SPELLCHECK_ATTRS}),
    )

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()


class PasswordResetConfirmForm(forms.Form):
    password1 = forms.CharField(
        label="New password",
        strip=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"autocomplete": "new-password", **NO_SPELLCHECK_ATTRS},
        ),
        help_text=password_validation.password_validators_help_text_html(),
    )
    password2 = forms.CharField(
        label="Confirm new password",
        strip=False,
        widget=forms.PasswordInput(
            render_value=False,
            attrs={"autocomplete": "new-password", **NO_SPELLCHECK_ATTRS},
        ),
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean(self):
        data = super().clean()
        if data.get("password1") and data.get("password2"):
            if data["password1"] != data["password2"]:
                self.add_error("password2", "The passwords do not match.")
            try:
                password_validation.validate_password(data["password1"], self.user)
            except ValidationError as exc:
                self.add_error("password1", exc)
        return data


class AvailabilityForm(forms.Form):
    """Set or clear a doctor's manual availability status."""

    CLEAR = "CLEAR"
    status = forms.ChoiceField(
        choices=(
            (DoctorAvailability.Status.AVAILABLE, "Available"),
            (DoctorAvailability.Status.BUSY, "Busy"),
            (DoctorAvailability.Status.OFF_DUTY, "Off duty"),
            (CLEAR, "Clear manual status (use my on-call windows)"),
        ),
        label="My status",
    )
    duration = forms.ChoiceField(
        choices=(
            ("none", "Until I change it"),
            ("1h", "For 1 hour"),
            ("4h", "For 4 hours"),
            ("end_of_day", "Until end of today"),
            ("custom", "Until a specific time"),
        ),
        initial="none",
        label="Keep this status",
    )
    status_until = forms.DateTimeField(
        required=False,
        label="Status until (Africa/Lagos time)",
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"],
        help_text="Only used with “Until a specific time”.",
    )
    note = forms.CharField(
        max_length=120,
        required=False,
        label="Short note (optional)",
        help_text=(
            "Linked hospitals can read this, e.g. “in theatre”. "
            "Never put patient details in this note."
        ),
        widget=forms.TextInput(attrs={"placeholder": "e.g. in theatre", **SPELLCHECK_ATTRS}),
    )

    def clean(self):
        data = super().clean()
        if data.get("status") == self.CLEAR:
            return data
        duration = data.get("duration")
        until = data.get("status_until")
        if duration == "custom":
            if not until:
                self.add_error("status_until", "Choose when this status ends.")
            elif until <= timezone.now():
                self.add_error("status_until", "That time has already passed.")
        elif until:
            self.add_error(
                "status_until",
                "Choose “Until a specific time” to use a specific end time.",
            )
        return data

    def resolved_until(self, now=None):
        """The status_until datetime for the chosen duration, or None."""
        from datetime import timedelta

        from .availability import end_of_day

        now = now or timezone.now()
        duration = self.cleaned_data["duration"]
        if duration == "1h":
            return now + timedelta(hours=1)
        if duration == "4h":
            return now + timedelta(hours=4)
        if duration == "end_of_day":
            return end_of_day(now)
        if duration == "custom":
            return self.cleaned_data["status_until"]
        return None


class OnCallWindowForm(forms.Form):
    weekday = forms.TypedChoiceField(choices=OnCallWindow.Weekday.choices, coerce=int, label="Day")
    start_time = forms.TimeField(
        label="From (Africa/Lagos time)",
        widget=forms.TimeInput(attrs={"type": "time"}),
    )
    end_time = forms.TimeField(
        label="Until",
        widget=forms.TimeInput(attrs={"type": "time"}),
        help_text="An end time earlier than the start crosses midnight into the next day.",
    )

    def __init__(self, *args, doctor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.doctor = doctor

    def clean(self):
        data = super().clean()
        start, end = data.get("start_time"), data.get("end_time")
        if start and end:
            if start == end:
                self.add_error("end_time", "The end time must differ from the start time.")
            elif (
                self.doctor is not None
                and OnCallWindow.objects.filter(
                    doctor=self.doctor,
                    weekday=data.get("weekday"),
                    start_time=start,
                    end_time=end,
                ).exists()
            ):
                self.add_error(None, "You already have that exact on-call window.")
        return data


class SpecialtyForm(forms.Form):
    """A doctor sets or updates their field/specialty."""

    specialty = forms.ChoiceField(
        choices=[("", "Choose your field / specialty")] + list(User.Specialty.choices),
        label="Field / specialty",
    )
    specialty_detail = forms.CharField(
        max_length=120,
        required=False,
        label="Your specialty (if Other)",
        help_text="Only needed when you choose Other.",
        widget=forms.TextInput(attrs={**SPELLCHECK_ATTRS}),
    )

    def clean(self):
        data = super().clean()
        if (
            data.get("specialty") == User.Specialty.OTHER
            and not data.get("specialty_detail", "").strip()
        ):
            self.add_error("specialty_detail", "Describe your field or specialty.")
        return data


class HospitalTransferForm(forms.Form):
    """Choose the approved hospital you now work at."""

    to_hospital = forms.ModelChoiceField(
        queryset=Hospital.objects.none(),
        label="Your new hospital or facility",
        help_text=(
            "Choose from the list the admin has approved. The new hospital's "
            "team or the admin will approve your move; you stay at your "
            "current hospital until then."
        ),
        empty_label="Choose your new hospital",
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        queryset = Hospital.objects.filter(is_approved=True).order_by("name")
        if user is not None and user.hospital_id:
            queryset = queryset.exclude(pk=user.hospital_id)
        self.fields["to_hospital"].queryset = queryset
        if not queryset.exists():
            self.fields["to_hospital"].help_text = (
                "No other approved hospital is in the list yet. Ask the admin "
                "to add your new hospital, then come back here."
            )
