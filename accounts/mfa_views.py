"""Account security and MFA views.

Enrollment, challenge, disable and recovery-code regeneration. Pending-MFA
isolation itself lives in accounts.middleware so no view can forget it.
Secrets and recovery codes appear only in these private, no-store POST
responses — never in URLs, logs or messages.
"""

import logging
import time
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from .forms import (
    HospitalTransferForm,
    MfaCodeForm,
    MfaDisableForm,
    MfaEnrollConfirmForm,
    PasswordConfirmForm,
    SpecialtyForm,
)
from .mfa import (
    ENROLLMENT_TTL_SECONDS,
    MfaUnavailable,
    audit,
    clear_mfa,
    delete_user_sessions,
    encrypt_secret,
    generate_recovery_codes,
    generate_secret,
    grouped_secret,
    mark_mfa_verified,
    mfa_key_configured,
    provisioning_qr_svg,
    provisioning_uri,
    session_mfa_verified,
    verify_second_factor,
    verify_totp,
)
from .models import MfaAuditEvent, User
from .services import pending_transfer
from .throttles import account_throttle
from .views import private_page

logger = logging.getLogger(__name__)


def safe_next(request, value):
    if (
        value
        and value.startswith("/")
        and not value.startswith("//")
        and url_has_allowed_host_and_scheme(
            value, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        )
    ):
        return value
    return None


def _default_url(user):
    return reverse("care:dashboard")


def _fresh_user(request):
    return User.objects.filter(pk=request.user.pk, is_active=True).first()


@private_page
@login_required
@require_http_methods(["GET"])
def security(request):
    user = _fresh_user(request)
    if user is None:
        return redirect("login")
    next_url = safe_next(request, request.GET.get("next"))
    if next_url:
        request.session["mfa_enroll_next"] = next_url
    return render(
        request,
        "accounts/security.html",
        {
            "account": user,
            "mfa_enabled": user.mfa_enabled,
            "mfa_required": getattr(settings, "MFA_REQUIRED", False),
            "mfa_key_configured": mfa_key_configured(),
            "specialty_form": SpecialtyForm(
                initial={"specialty": user.specialty, "specialty_detail": user.specialty_detail}
            )
            if user.role == User.Role.DOCTOR
            else None,
            "recovery_remaining": user.mfa_recovery_codes.filter(used_at__isnull=True).count()
            if user.mfa_enabled
            else 0,
            # Hospital-attached users can ask to change hospital here;
            # doctors connect to many hospitals by invitation instead.
            "transfer_form": HospitalTransferForm(user=user)
            if user.role in User.HOSPITAL_ROLES
            else None,
            "pending_transfer": pending_transfer(user.pk)
            if user.role in User.HOSPITAL_ROLES
            else None,
            "current_hospital": user.hospital,
        },
    )


@private_page
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def mfa_enroll(request):
    user = _fresh_user(request)
    if user is None:
        return redirect("login")
    if user.mfa_enabled:
        return redirect("accounts:security")
    form = PasswordConfirmForm(request.POST or None)
    if request.method == "POST":
        limited = account_throttle(request, "mfa-confirm", user.email)
        if limited is not None:
            return limited
        if form.is_valid():
            if not user.check_password(form.cleaned_data["password"]):
                form.add_error("password", "That password is not correct.")
            elif not mfa_key_configured():
                form.add_error(
                    None,
                    "MFA enrollment is unavailable until the service owner "
                    "configures MFA_SECRET_KEY.",
                )
            else:
                secret = generate_secret()
                with transaction.atomic():
                    locked = User.objects.select_for_update().get(pk=user.pk)
                    if locked.mfa_enabled:
                        return redirect("accounts:security")
                    locked.mfa_pending_secret_ciphertext = encrypt_secret(locked, secret)
                    locked.mfa_pending_created_at = timezone.now()
                    locked.save(
                        update_fields=[
                            "mfa_pending_secret_ciphertext",
                            "mfa_pending_created_at",
                        ]
                    )
                # The secret is shown only in this response.
                return render(
                    request,
                    "accounts/mfa_enroll_confirm.html",
                    {
                        "form": MfaEnrollConfirmForm(),
                        "secret_grouped": grouped_secret(secret),
                        "provisioning_uri": provisioning_uri(user, secret),
                        "qr_svg": provisioning_qr_svg(provisioning_uri(user, secret)),
                    },
                )
    return render(
        request,
        "accounts/mfa_enroll.html",
        {
            "form": form,
            "mfa_required": getattr(settings, "MFA_REQUIRED", False),
            "mfa_key_configured": mfa_key_configured(),
        },
        status=400 if request.method == "POST" else 200,
    )


@private_page
@login_required
@sensitive_post_parameters()
@require_POST
def mfa_enroll_confirm(request):
    user = _fresh_user(request)
    if user is None:
        return redirect("login")
    if user.mfa_enabled:
        return redirect("accounts:security")
    limited = account_throttle(request, "mfa-confirm", user.email)
    if limited is not None:
        return limited
    form = MfaEnrollConfirmForm(request.POST)
    error = None
    codes = None
    if form.is_valid():
        try:
            with transaction.atomic():
                locked = User.objects.select_for_update().get(pk=user.pk)
                pending_at = locked.mfa_pending_created_at
                if (
                    locked.mfa_enabled
                    or not locked.mfa_pending_secret_ciphertext
                    or pending_at is None
                    or (timezone.now() - pending_at).total_seconds() > ENROLLMENT_TTL_SECONDS
                ):
                    locked.mfa_pending_secret_ciphertext = ""
                    locked.mfa_pending_created_at = None
                    locked.save(
                        update_fields=["mfa_pending_secret_ciphertext", "mfa_pending_created_at"]
                    )
                    error = "That enrollment has expired. Start again to get a new secret."
                else:
                    counter = verify_totp(
                        locked,
                        form.cleaned_data["code"],
                        ciphertext=locked.mfa_pending_secret_ciphertext,
                        last_counter=None,
                    )
                    if counter is None:
                        error = "That code did not match. Check the app and try the next code."
                    else:
                        locked.mfa_secret_ciphertext = locked.mfa_pending_secret_ciphertext
                        locked.mfa_pending_secret_ciphertext = ""
                        locked.mfa_pending_created_at = None
                        locked.mfa_enabled_at = timezone.now()
                        # The enrollment code itself can never be replayed.
                        locked.mfa_last_counter = counter
                        locked.save(
                            update_fields=[
                                "mfa_secret_ciphertext",
                                "mfa_pending_secret_ciphertext",
                                "mfa_pending_created_at",
                                "mfa_enabled_at",
                                "mfa_last_counter",
                            ]
                        )
                        codes = generate_recovery_codes(locked)
                        audit(locked, locked, MfaAuditEvent.Event.ENROLLED)
                        user = locked
        except MfaUnavailable:
            error = (
                "MFA enrollment is unavailable until the service owner configures MFA_SECRET_KEY."
            )
    if codes is not None:
        request.session.cycle_key()
        request.session["mfa_version"] = user.mfa_session_version
        mark_mfa_verified(request, user)
        continue_url = safe_next(request, request.session.pop("mfa_enroll_next", None)) or (
            _default_url(user)
        )
        return render(
            request,
            "accounts/mfa_recovery_codes.html",
            {"codes": codes, "continue_url": continue_url, "enrolled": True},
        )
    if error:
        form.add_error("code", error)
    return render(
        request,
        "accounts/mfa_enroll_confirm.html",
        {"form": form, "secret_grouped": "", "provisioning_uri": "", "qr_svg": ""},
        status=400,
    )


@private_page
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def mfa_challenge(request):
    user = _fresh_user(request)
    if user is None:
        return redirect("login")
    next_url = safe_next(
        request, request.POST.get("next") or request.GET.get("next")
    ) or _default_url(user)
    if not user.mfa_enabled or session_mfa_verified(request, user):
        return redirect(next_url)
    form = MfaCodeForm(request.POST or None)
    if request.method == "POST":
        limited = account_throttle(request, "mfa-challenge", user.email)
        if limited is not None:
            return limited
        if form.is_valid():
            try:
                with transaction.atomic():
                    locked = User.objects.select_for_update().get(pk=user.pk)
                    ok = locked.mfa_enabled and verify_second_factor(
                        locked, form.cleaned_data["code"]
                    )
                    user = locked
            except MfaUnavailable:
                ok = False
                form.add_error(
                    "code",
                    "Authenticator codes are unavailable right now. "
                    "Use a recovery code, or contact the service owner.",
                )
            if ok:
                mark_mfa_verified(request, user)
                request.session["mfa_version"] = user.mfa_session_version
                request.session.cycle_key()
                return redirect(next_url)
            if not form.errors:
                form.add_error("code", "That code did not match. Try the next code.")
    return render(
        request,
        "accounts/mfa_challenge.html",
        {
            "form": form,
            "next": next_url,
            "mfa_key_configured": mfa_key_configured(),
        },
        status=400 if request.method == "POST" else 200,
    )


def _password_and_factor(request, user, form):
    """Check password + second factor under the user lock. Returns user or None."""
    if not user.check_password(form.cleaned_data["password"]):
        form.add_error("password", "That password is not correct.")
        return None
    try:
        with transaction.atomic():
            locked = User.objects.select_for_update().get(pk=user.pk)
            if not locked.mfa_enabled or not verify_second_factor(
                locked, form.cleaned_data["code"]
            ):
                form.add_error("code", "That code did not match. Try the next code.")
                return None
            return locked
    except MfaUnavailable:
        form.add_error(
            "code",
            "Authenticator codes are unavailable right now. "
            "Use a recovery code, or contact the service owner.",
        )
        return None


@private_page
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def mfa_disable(request):
    user = _fresh_user(request)
    if user is None:
        return redirect("login")
    if not user.mfa_enabled:
        return redirect("accounts:security")
    form = MfaDisableForm(request.POST or None)
    if request.method == "POST":
        limited = account_throttle(request, "mfa-confirm", user.email)
        if limited is not None:
            return limited
        if form.is_valid():
            locked = _password_and_factor(request, user, form)
            if locked is not None:
                with transaction.atomic():
                    locked = User.objects.select_for_update().get(pk=locked.pk)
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
                    audit(locked, locked, MfaAuditEvent.Event.DISABLED)
                    user = locked
                request.session.cycle_key()
                request.session["mfa_version"] = user.mfa_session_version
                request.session.pop("mfa_verified", None)
                request.session.pop("mfa_pending_since", None)
                delete_user_sessions(user, keep_session_key=request.session.session_key)
                messages.success(request, "Multi-factor authentication is now off.")
                if getattr(settings, "MFA_REQUIRED", False):
                    messages.warning(
                        request,
                        "MFA is required for this service, so you must enroll again "
                        "before using the app.",
                    )
                return redirect("accounts:security")
    return render(
        request,
        "accounts/mfa_disable.html",
        {"form": form},
        status=400 if request.method == "POST" else 200,
    )


@private_page
@login_required
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def mfa_regenerate_recovery(request):
    user = _fresh_user(request)
    if user is None:
        return redirect("login")
    if not user.mfa_enabled:
        return redirect("accounts:security")
    form = MfaDisableForm(request.POST or None)
    if request.method == "POST":
        limited = account_throttle(request, "mfa-confirm", user.email)
        if limited is not None:
            return limited
        if form.is_valid():
            locked = _password_and_factor(request, user, form)
            if locked is not None:
                with transaction.atomic():
                    locked = User.objects.select_for_update().get(pk=locked.pk)
                    codes = generate_recovery_codes(locked)
                    audit(locked, locked, MfaAuditEvent.Event.RECOVERY_REGENERATED)
                return render(
                    request,
                    "accounts/mfa_recovery_codes.html",
                    {
                        "codes": codes,
                        "continue_url": reverse("accounts:security"),
                        "enrolled": False,
                    },
                )
    return render(
        request,
        "accounts/mfa_regenerate.html",
        {"form": form},
        status=400 if request.method == "POST" else 200,
    )


def challenge_url(next_url):
    return reverse("accounts:mfa-challenge") + "?" + urlencode({"next": next_url})


def start_pending(request, user):
    request.session["mfa_version"] = user.mfa_session_version
    request.session.pop("mfa_verified", None)
    request.session["mfa_pending_since"] = int(time.time())
