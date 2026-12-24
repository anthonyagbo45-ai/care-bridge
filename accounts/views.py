import logging
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login as auth_login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.db import DatabaseError, IntegrityError, transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from .availability import attach_availability, effective_availability
from .forms import (
    AvailabilityForm,
    EmailAuthenticationForm,
    HospitalTransferForm,
    InviteDoctorForm,
    OnCallWindowForm,
    PasswordResetConfirmForm,
    PasswordResetRequestForm,
    RegistrationForm,
    SpecialtyForm,
)
from .models import DoctorAvailability, HospitalTransferRequest, LocumLink, OnCallWindow, User
from .services import (
    cancel_hospital_transfer,
    change_link,
    decide_hospital_transfer,
    eligible,
    invite_doctor,
    request_hospital_transfer,
    set_care_worker_active,
)
from .throttles import account_throttle
from .tokens import (
    activation_token,
    password_reset_token,
    valid_activation_token,
    valid_password_reset_token,
)

logger = logging.getLogger(__name__)


def _send_activation(request, user):
    url = request.build_absolute_uri(
        reverse(
            "accounts:activate",
            kwargs={
                "uid": urlsafe_base64_encode(force_bytes(user.pk)),
                "token": activation_token(user),
            },
        )
    )
    try:
        send_mail(
            "Confirm your Care Bridge email address",
            "Confirm this email address to continue registration:\n\n"
            f"{url}\n\nThis link expires in 24 hours. Open the page and confirm the request. "
            "Hospital, care worker and doctor approval are separate owner checks. "
            "If you did not register, you can ignore this message.",
            settings.DEFAULT_FROM_EMAIL,
            [user.email],
        )
    except Exception:
        # A transport failure must not expose credentials or confirm an email.
        # The account remains unverified and can request a fresh delivery later.
        logger.warning("Email activation delivery unavailable.")


class SignInView(LoginView):
    template_name = "registration/login.html"
    authentication_form = EmailAuthenticationForm
    redirect_authenticated_user = True

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["mfa_expired"] = self.request.GET.get("mfa_expired") == "1"
        return context

    def form_valid(self, form):
        # Password is only the first factor. Users with MFA enabled go to
        # the challenge in a pending session that the MFA middleware keeps
        # away from every app page; MFA_REQUIRED users without MFA must
        # enroll first. Password reset never clears MFA, so a reset is
        # always followed by this same challenge.
        from .mfa_views import challenge_url, start_pending

        user = form.get_user()
        auth_login(self.request, user)
        success_url = self.get_success_url()
        if user.mfa_enabled:
            start_pending(self.request, user)
            return redirect(challenge_url(success_url))
        self.request.session["mfa_version"] = user.mfa_session_version
        self.request.session.pop("mfa_verified", None)
        self.request.session.pop("mfa_pending_since", None)
        if getattr(settings, "MFA_REQUIRED", False):
            from urllib.parse import quote

            return redirect(reverse("accounts:security") + "?next=" + quote(success_url, safe=""))
        return redirect(success_url)

    def dispatch(self, request, *args, **kwargs):
        if request.method == "POST":
            limited = account_throttle(request, "login", request.POST.get("username", ""))
            if limited is not None:
                return limited
        response = super().dispatch(request, *args, **kwargs)
        response["Cache-Control"] = "private, no-store, max-age=0"
        response["Pragma"] = "no-cache"
        return response


def private_page(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            response = view(request, *args, **kwargs)
        except DatabaseError:
            response = HttpResponse(
                "This service is temporarily unavailable. Please try again.", status=503
            )
        response["Cache-Control"] = "private, no-store, max-age=0"
        response["Pragma"] = "no-cache"
        return response

    return wrapped


@private_page
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def register(request):
    if request.user.is_authenticated:
        return redirect("care:dashboard")
    if request.method == "POST":
        limited = account_throttle(request, "register", request.POST.get("email", ""))
        if limited is not None:
            return limited
    form = RegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            user = form.save()
        except IntegrityError:
            # Existing accounts receive the same public result as a new account.
            return redirect("accounts:registration-done")
        else:
            _send_activation(request, user)
            return redirect("accounts:registration-done")
    return render(request, "accounts/register.html", {"form": form})


@private_page
@require_http_methods(["GET"])
def registration_done(request):
    # With the console email backend (local development) the verification
    # link is printed in the server terminal instead of being delivered.
    console_email = settings.EMAIL_BACKEND.endswith("console.EmailBackend")
    return render(request, "accounts/registration_done.html", {"console_email": console_email})


@private_page
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def resend(request):
    from django import forms

    class ResendForm(forms.Form):
        email = forms.EmailField(
            label="Email address",
            widget=forms.EmailInput(
                attrs={
                    "autocomplete": "email",
                    "spellcheck": "false",
                    "autocorrect": "off",
                    "autocapitalize": "none",
                }
            ),
        )

    form = ResendForm(request.POST or None)
    if request.method == "POST":
        limited = account_throttle(request, "register", request.POST.get("email", ""))
        if limited is not None:
            return limited
        if form.is_valid():
            user = User.objects.filter(
                email__iexact=form.cleaned_data["email"],
                is_active=True,
                email_verified_at__isnull=True,
            ).first()
            if user:
                _send_activation(request, user)
            return redirect("accounts:registration-done")
    return render(request, "accounts/resend.html", {"form": form})


def _activation_user(uid):
    try:
        return User.objects.filter(pk=force_str(urlsafe_base64_decode(uid))).first()
    except (TypeError, ValueError, OverflowError, UnicodeDecodeError):
        return None


@private_page
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def activate(request, uid, token):
    user = _activation_user(uid)
    valid = bool(user and user.is_active and valid_activation_token(user, token))
    activated = False
    if request.method == "POST" and valid:
        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=user.pk)
            valid = user.is_active and valid_activation_token(user, token)
            if valid:
                if user.email_verified_at is None:
                    user.email_verified_at = timezone.now()
                    user.email_token_version += 1
                    user.save(update_fields=["email_verified_at", "email_token_version"])
                activated = True
    return render(
        request,
        "accounts/activate.html",
        {
            "activation_valid": valid,
            "activated": activated,
        },
        status=200 if valid else 400,
    )


def _links_context(request, form=None):
    user = User.objects.filter(pk=request.user.pk).first()
    if not user or not user.is_active or not user.email_verified_at:
        raise PermissionDenied
    allowed = eligible(user)
    is_staff = user.role == User.Role.STAFF
    is_bedside = user.role in User.BEDSIDE_ROLES
    is_nurse = is_bedside
    is_doctor = user.role == User.Role.DOCTOR
    if is_bedside:
        links = (
            LocumLink.objects.filter(hospital_id=user.hospital_id)
            if user.hospital_id
            else LocumLink.objects.none()
        )
        role_name = user.get_role_display()
        if allowed:
            status = f"Your {role_name} registration is verified."
            if user.registration_expires_at:
                status += (
                    f" Registration verification expires {user.registration_expires_at:%d %b %Y}."
                )
        elif user.registration_expired:
            status = (
                f"Your {user.registration_body} registration verification has expired. "
                "Patient cases are paused until the service owner re-verifies "
                "your registration."
            )
        elif not user.hospital or not user.hospital.is_approved:
            status = "Your hospital or facility is awaiting owner approval."
        else:
            status = f"Your {role_name} registration verification is awaiting owner review."
    elif is_staff:
        links = (
            LocumLink.objects.filter(hospital_id=user.hospital_id)
            if user.hospital_id
            else LocumLink.objects.none()
        )
        status = (
            "Your hospital is approved." if allowed else "Your hospital is awaiting owner approval."
        )
    elif is_doctor:
        links = LocumLink.objects.filter(doctor=user)
        if allowed:
            status = "Your doctor account is verified."
            if user.doctor_verification_expires_at:
                status += (
                    f" Licence verification expires {user.doctor_verification_expires_at:%d %b %Y}."
                )
        elif user.verification_expired:
            status = (
                "Your licence verification has expired. Patient cases are paused "
                "until the service owner re-verifies your registration."
            )
        else:
            status = "Your doctor verification is awaiting owner review."
    else:
        raise PermissionDenied
    specialty = request.GET.get("specialty", "")
    if specialty not in User.Specialty.values:
        specialty = ""
    if specialty and not is_doctor:
        links = links.filter(doctor__specialty=specialty)
    links = links.select_related("hospital", "doctor")
    page = Paginator(links, 20).get_page(request.GET.get("page"))
    if is_staff:
        # Availability is shown only for doctors with an active link to
        # this hospital; pending/declined/revoked links reveal nothing.
        active_doctors = [
            link.doctor for link in page.object_list if link.state == LocumLink.State.ACTIVE
        ]
        attach_availability(active_doctors)
    return {
        "user": user,
        "links": page.object_list,
        "page_obj": page,
        "form": form or InviteDoctorForm(),
        "is_staff_user": is_staff,
        "is_nurse": is_nurse,
        "is_bedside": is_bedside,
        "specialty_choices": User.Specialty.choices,
        "selected_specialty": specialty,
        "is_doctor": is_doctor,
        "eligible": allowed,
        "eligibility_message": status,
    }


@private_page
@login_required
@require_http_methods(["GET"])
def links(request):
    return render(request, "accounts/links.html", _links_context(request))


@private_page
@login_required
@sensitive_post_parameters()
@require_POST
def link_invite(request):
    form = InviteDoctorForm(request.POST)
    if form.is_valid():
        try:
            invite_doctor(request.user.pk, form.cleaned_data["doctor_email"])
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(
                request, "Invitation sent. The doctor must accept before receiving cases."
            )
            return redirect("accounts:links")
    return render(request, "accounts/links.html", _links_context(request, form), status=400)


@private_page
@login_required
@sensitive_post_parameters()
@require_POST
def link_action(request, link_id, action):
    try:
        change_link(request.user.pk, link_id, action)
    except ValidationError:
        messages.error(request, "The link changed before this request. Review its current status.")
        return redirect("accounts:links")
    messages.success(request, "Hospital–doctor link updated.")
    return redirect("accounts:links")


def _send_password_reset(request, user):
    url = request.build_absolute_uri(
        reverse(
            "accounts:password-reset-confirm",
            kwargs={
                "uid": urlsafe_base64_encode(force_bytes(user.pk)),
                "token": password_reset_token(user),
            },
        )
    )
    try:
        send_mail(
            "Reset your Care Bridge password",
            "Use this link to choose a new Care Bridge password:\n\n"
            f"{url}\n\nThis link expires in 1 hour and can be used once. "
            "If you did not request a password reset, you can ignore this message; "
            "your password will not change.",
            settings.DEFAULT_FROM_EMAIL,
            [user.email],
        )
    except Exception:
        # Never confirm account existence or leak transport details.
        logger.warning("Password reset delivery unavailable.")


@private_page
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def password_reset(request):
    form = PasswordResetRequestForm(request.POST or None)
    if request.method == "POST":
        limited = account_throttle(request, "password-reset", request.POST.get("email", ""))
        if limited is not None:
            return limited
        if form.is_valid():
            user = User.objects.filter(
                email__iexact=form.cleaned_data["email"],
                is_active=True,
                email_verified_at__isnull=False,
            ).first()
            if user:
                _send_password_reset(request, user)
            # Identical result whether or not the account exists.
            return redirect("accounts:password-reset-done")
    return render(request, "accounts/password_reset.html", {"form": form})


@private_page
@require_http_methods(["GET"])
def password_reset_done(request):
    return render(request, "accounts/password_reset_done.html")


@private_page
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def password_reset_confirm(request, uid, token):
    user = _activation_user(uid)
    valid = bool(
        user
        and user.is_active
        and user.email_verified_at
        and valid_password_reset_token(user, token)
    )
    form = PasswordResetConfirmForm(request.POST or None, user=user)
    if request.method == "POST" and valid:
        limited = account_throttle(request, "password-reset-confirm", user.email)
        if limited is not None:
            return limited
        if form.is_valid():
            with transaction.atomic():
                locked = User.objects.select_for_update().get(pk=user.pk)
                valid = bool(
                    locked.is_active
                    and locked.email_verified_at
                    and valid_password_reset_token(locked, token)
                )
                if valid:
                    locked.set_password(form.cleaned_data["password1"])
                    # Consume this and every other outstanding email link.
                    # Django session auth hashes derive from the password, so
                    # existing sessions for this account stop being accepted.
                    locked.email_token_version += 1
                    locked.save(update_fields=["password", "email_token_version"])
            if valid:
                messages.success(
                    request, "Your password has been reset. Sign in with your new password."
                )
                return redirect("login")
    return render(
        request,
        "accounts/password_reset_confirm.html",
        {"form": form, "reset_valid": valid},
        status=200 if valid and request.method == "GET" else 400,
    )


@private_page
@login_required
@require_POST
def notification_preference(request):
    """Turn privacy-safe case email notifications on or off for yourself."""
    enabled = request.POST.get("email_notifications_enabled") == "on"
    with transaction.atomic():
        user = User.objects.select_for_update().filter(pk=request.user.pk, is_active=True).first()
        if user is None:
            return redirect("login")
        user.email_notifications_enabled = enabled
        user.save(update_fields=["email_notifications_enabled"])
    messages.success(
        request,
        "Email notifications are on." if enabled else "Email notifications are off.",
    )
    return redirect("accounts:security")


def _doctor_or_denied(request):
    user = User.objects.filter(pk=request.user.pk).first()
    if (
        not user
        or not user.is_active
        or not user.email_verified_at
        or user.role != User.Role.DOCTOR
    ):
        raise PermissionDenied
    return user


def _availability_context(request, doctor, availability_form=None, window_form=None):
    manual = DoctorAvailability.objects.filter(doctor=doctor).first()
    windows = list(doctor.on_call_windows.all())
    if availability_form is None:
        initial = {}
        if manual:
            initial = {
                "status": manual.status,
                "duration": "custom" if manual.status_until else "none",
                "status_until": manual.status_until,
                "note": manual.note,
            }
        availability_form = AvailabilityForm(initial=initial)
    return {
        "user": doctor,
        "effective": effective_availability(doctor, manual=manual, windows=windows),
        "manual": manual,
        "windows": windows,
        "availability_form": availability_form,
        "window_form": window_form or OnCallWindowForm(doctor=doctor),
    }


@private_page
@login_required
@require_http_methods(["GET"])
def availability(request):
    doctor = _doctor_or_denied(request)
    return render(request, "accounts/availability.html", _availability_context(request, doctor))


@private_page
@login_required
@sensitive_post_parameters()
@require_POST
def availability_update(request):
    doctor = _doctor_or_denied(request)
    form = AvailabilityForm(request.POST)
    if not form.is_valid():
        return render(
            request,
            "accounts/availability.html",
            _availability_context(request, doctor, availability_form=form),
            status=400,
        )
    with transaction.atomic():
        locked = User.objects.select_for_update().get(pk=doctor.pk)
        if form.cleaned_data["status"] == AvailabilityForm.CLEAR:
            DoctorAvailability.objects.filter(doctor=locked).delete()
            messages.success(request, "Manual status cleared. Your on-call windows now apply.")
        else:
            DoctorAvailability.objects.update_or_create(
                doctor=locked,
                defaults={
                    "status": form.cleaned_data["status"],
                    "status_until": form.resolved_until(),
                    "note": form.cleaned_data["note"].strip(),
                },
            )
            messages.success(request, "Your availability has been updated.")
    return redirect("accounts:availability")


@private_page
@login_required
@sensitive_post_parameters()
@require_POST
def on_call_window_add(request):
    doctor = _doctor_or_denied(request)
    form = OnCallWindowForm(request.POST, doctor=doctor)
    if not form.is_valid():
        return render(
            request,
            "accounts/availability.html",
            _availability_context(request, doctor, window_form=form),
            status=400,
        )
    try:
        with transaction.atomic():
            OnCallWindow.objects.create(
                doctor=doctor,
                weekday=form.cleaned_data["weekday"],
                start_time=form.cleaned_data["start_time"],
                end_time=form.cleaned_data["end_time"],
            )
    except IntegrityError:
        form.add_error(None, "You already have that exact on-call window.")
        return render(
            request,
            "accounts/availability.html",
            _availability_context(request, doctor, window_form=form),
            status=400,
        )
    messages.success(request, "On-call window added.")
    return redirect("accounts:availability")


@private_page
@login_required
@require_POST
def on_call_window_delete(request, window_id):
    doctor = _doctor_or_denied(request)
    deleted, _ = OnCallWindow.objects.filter(pk=window_id, doctor=doctor).delete()
    if not deleted:
        raise PermissionDenied
    messages.success(request, "On-call window removed.")
    return redirect("accounts:availability")


def _care_team_context(request):
    user = User.objects.filter(pk=request.user.pk).first()
    if not user or user.role != User.Role.STAFF or not eligible(user):
        raise PermissionDenied
    workers = User.objects.filter(
        role__in=User.BEDSIDE_ROLES, hospital_id=user.hospital_id
    ).order_by("role", "first_name", "email")
    page = Paginator(workers, 30).get_page(request.GET.get("page"))
    incoming_transfers = (
        HospitalTransferRequest.objects.filter(
            to_hospital_id=user.hospital_id,
            state=HospitalTransferRequest.State.PENDING,
        )
        .select_related("user", "from_hospital")
        .order_by("requested_at")
    )
    return {
        "user": user,
        "workers": page.object_list,
        "nurses": page.object_list,
        "page_obj": page,
        "incoming_transfers": incoming_transfers,
    }


@private_page
@login_required
@require_http_methods(["GET"])
def care_team(request):
    return render(request, "accounts/care_team.html", _care_team_context(request))


def nurses(request):
    """Backward-compatible alias for the care-team page."""
    return care_team(request)


@private_page
@login_required
@sensitive_post_parameters()
@require_POST
def care_worker_action(request, worker_id, action):
    if action not in {"deactivate", "reactivate"}:
        raise PermissionDenied
    worker = set_care_worker_active(request.user.pk, worker_id, active=action == "reactivate")
    messages.success(
        request,
        f"{worker.get_role_display()} account reactivated."
        if action == "reactivate"
        else (
            f"{worker.get_role_display()} account deactivated. Their access has ended immediately."
        ),
    )
    return redirect("accounts:care-team")


def nurse_action(request, nurse_id, action):
    return care_worker_action(request, nurse_id, action)


@private_page
@login_required
@sensitive_post_parameters()
@require_POST
def specialty_update(request):
    """A doctor sets/updates their own field or specialty."""
    doctor = _doctor_or_denied(request)
    form = SpecialtyForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose a valid field or specialty.")
        return redirect("accounts:security")
    with transaction.atomic():
        locked = User.objects.select_for_update().get(pk=doctor.pk)
        locked.specialty = form.cleaned_data["specialty"]
        locked.specialty_detail = form.cleaned_data["specialty_detail"].strip()
        locked.full_clean(exclude=["password"])
        locked.save(update_fields=["specialty", "specialty_detail"])
    messages.success(request, "Your specialty has been updated.")
    return redirect("accounts:security")


@private_page
@login_required
@sensitive_post_parameters()
@require_POST
def hospital_transfer_request(request):
    """Ask to change to another approved hospital (Security page)."""
    form = HospitalTransferForm(request.POST, user=request.user)
    if not form.is_valid():
        messages.error(request, "Choose your new hospital from the list.")
        return redirect("accounts:security")
    try:
        transfer = request_hospital_transfer(request.user.pk, form.cleaned_data["to_hospital"].pk)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("accounts:security")
    messages.success(
        request,
        f"Your request to move to {transfer.to_hospital.name} has been sent. "
        "You stay at your current hospital until the new hospital's team or "
        "the admin approves it.",
    )
    return redirect("accounts:security")


@private_page
@login_required
@require_POST
def hospital_transfer_cancel(request):
    try:
        cancel_hospital_transfer(request.user.pk)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, "Your hospital change request has been cancelled.")
    return redirect("accounts:security")


@private_page
@login_required
@sensitive_post_parameters()
@require_POST
def hospital_transfer_decide(request, transfer_id, action):
    """Destination hospital team approves/rejects an incoming move."""
    if action not in {"approve", "reject"}:
        raise PermissionDenied
    try:
        transfer = decide_hospital_transfer(
            request.user.pk, transfer_id, approve=action == "approve"
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("accounts:care-team")
    if action == "approve":
        messages.success(
            request,
            f"{transfer.user.get_full_name() or transfer.user.email} has joined "
            f"{transfer.to_hospital.name}.",
        )
    else:
        messages.success(request, "The hospital change request was not approved.")
    return redirect("accounts:care-team")
