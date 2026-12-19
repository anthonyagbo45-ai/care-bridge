"""Password reset and licence-expiry tests; fictional accounts only."""

import re
from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.core.exceptions import ValidationError
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from .forms import AdminUserChangeForm
from .models import User
from .services import eligible, invite_doctor
from .tests import PASSWORD, AccountFixture
from .tokens import activation_token, password_reset_token, valid_password_reset_token

NEW_PASSWORD = "Fictional-new-passphrase-42!"


class PasswordResetTests(AccountFixture):
    def reset_url(self, user, token=None):
        return reverse(
            "accounts:password-reset-confirm",
            kwargs={
                "uid": urlsafe_base64_encode(force_bytes(user.pk)),
                "token": token or password_reset_token(user),
            },
        )

    def test_request_is_generic_and_only_emails_confirmed_accounts(self):
        url = reverse("accounts:password-reset")
        known = self.client.post(url, {"email": self.doctor.email})
        unknown = self.client.post(url, {"email": "nobody@example.invalid"})
        unverified = User.objects.create_user(
            "unverified@example.invalid", PASSWORD, role=User.Role.DOCTOR
        )
        pending = self.client.post(url, {"email": unverified.email})
        for response in (known, unknown, pending):
            self.assertRedirects(response, reverse("accounts:password-reset-done"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.doctor.email])
        self.assertIn("/accounts/password-reset/", mail.outbox[0].body)

    def test_email_link_resets_once_and_old_password_and_sessions_stop_working(self):
        self.client.post(reverse("accounts:password-reset"), {"email": self.doctor.email})
        match = re.search(r"(/accounts/password-reset/\S+)", mail.outbox[0].body)
        self.assertIsNotNone(match)
        url = match.group(1)
        other_session = Client()
        other_session.force_login(self.doctor)
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, {"password1": NEW_PASSWORD, "password2": NEW_PASSWORD})
        self.assertRedirects(response, reverse("login"))
        self.doctor.refresh_from_db()
        self.assertTrue(self.doctor.check_password(NEW_PASSWORD))
        self.assertFalse(self.doctor.check_password(PASSWORD))
        # Single use: replaying the same link is refused.
        replay = self.client.post(url, {"password1": PASSWORD, "password2": PASSWORD})
        self.assertEqual(replay.status_code, 400)
        self.doctor.refresh_from_db()
        self.assertTrue(self.doctor.check_password(NEW_PASSWORD))
        # The pre-reset session no longer authenticates.
        self.assertEqual(other_session.get(reverse("accounts:links")).status_code, 302)

    def test_activation_token_cannot_reset_and_reset_token_expires(self):
        url = self.reset_url(self.doctor, activation_token(self.doctor))
        self.assertEqual(self.client.get(url).status_code, 400)
        token = password_reset_token(self.doctor)
        self.assertTrue(valid_password_reset_token(self.doctor, token))
        import time

        with patch("django.core.signing.time.time", return_value=time.time() + 2 * 60 * 60):
            self.assertFalse(valid_password_reset_token(self.doctor, token))
        # A token minted for another account does not validate here.
        self.assertFalse(valid_password_reset_token(self.staff, token))

    def test_weak_or_mismatched_password_does_not_consume_link(self):
        url = self.reset_url(self.doctor)
        weak = self.client.post(url, {"password1": "short", "password2": "short"})
        self.assertEqual(weak.status_code, 400)
        mismatch = self.client.post(
            url, {"password1": NEW_PASSWORD, "password2": NEW_PASSWORD + "x"}
        )
        self.assertEqual(mismatch.status_code, 400)
        ok = self.client.post(url, {"password1": NEW_PASSWORD, "password2": NEW_PASSWORD})
        self.assertRedirects(ok, reverse("login"))

    def test_reset_request_is_throttled(self):
        url = reverse("accounts:password-reset")
        for _ in range(3):
            self.assertEqual(self.client.post(url, {"email": self.doctor.email}).status_code, 302)
        blocked = self.client.post(url, {"email": self.doctor.email})
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("no-store", blocked["Cache-Control"])

    def test_reset_confirm_requires_csrf(self):
        csrf_client = Client(enforce_csrf_checks=True)
        response = csrf_client.post(
            self.reset_url(self.doctor),
            {"password1": NEW_PASSWORD, "password2": NEW_PASSWORD},
        )
        self.assertEqual(response.status_code, 403)


class LicenceExpiryTests(AccountFixture):
    def expire(self, user=None):
        user = user or self.doctor
        User.objects.filter(pk=user.pk).update(
            doctor_verified_at=timezone.now() - timedelta(days=400),
            doctor_verification_expires_at=timezone.now() - timedelta(days=1),
        )
        user.refresh_from_db()
        return user

    def test_existing_verified_doctor_without_expiry_keeps_working(self):
        self.assertIsNone(self.doctor.doctor_verification_expires_at)
        self.assertTrue(self.doctor.verification_current())
        self.assertTrue(eligible(self.doctor))

    def test_expired_doctor_is_not_eligible_or_invitable(self):
        self.expire()
        self.assertTrue(self.doctor.verification_expired)
        self.assertFalse(eligible(self.doctor))
        with self.assertRaises(ValidationError):
            invite_doctor(self.staff.pk, self.doctor.email)

    def test_future_expiry_keeps_doctor_eligible(self):
        User.objects.filter(pk=self.doctor.pk).update(
            doctor_verified_at=timezone.now(),
            doctor_verification_expires_at=timezone.now() + timedelta(days=30),
        )
        self.assertTrue(eligible(self.doctor))

    def test_expired_doctor_sees_clear_message_on_links_page(self):
        self.expire()
        self.client.force_login(self.doctor)
        response = self.client.get(reverse("accounts:links"))
        self.assertContains(response, "licence verification has expired")
        self.assertContains(response, "re-verification required")

    def test_owner_form_requires_future_expiry_for_verified_doctor(self):
        data = {
            "email": self.doctor.email,
            "first_name": self.doctor.first_name,
            "last_name": "",
            "role": User.Role.DOCTOR,
            "hospital": "",
            "email_verified_at": timezone.now().strftime("%Y-%m-%d %H:%M:%S"),
            "registration_number": "FICTIONAL-1",
            "doctor_verified": "on",
            "verification_reference": "Fictional register check",
            "doctor_verified_at": timezone.now().strftime("%Y-%m-%d %H:%M:%S"),
            "doctor_verification_expires_at": "",
            "is_active": "on",
            "date_joined": self.doctor.date_joined.strftime("%Y-%m-%d %H:%M:%S"),
        }
        form = AdminUserChangeForm(data, instance=self.doctor)
        self.assertFalse(form.is_valid())
        self.assertIn("doctor_verification_expires_at", form.errors)
        data["doctor_verification_expires_at"] = (timezone.now() - timedelta(days=1)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        form = AdminUserChangeForm(data, instance=self.doctor)
        self.assertFalse(form.is_valid())
        data["doctor_verification_expires_at"] = (timezone.now() + timedelta(days=365)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        form = AdminUserChangeForm(data, instance=self.doctor)
        self.assertTrue(form.is_valid(), form.errors)
