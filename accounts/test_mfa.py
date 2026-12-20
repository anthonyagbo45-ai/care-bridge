"""MFA tests; fictional accounts only, no external authenticator needed."""

import io
import re
import time
import uuid

from django.contrib.admin.models import LogEntry
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from .mfa import (
    decrypt_secret,
    encrypt_secret,
    generate_secret,
    provisioning_qr_svg,
    provisioning_uri,
    totp_code,
)
from .models import MfaAuditEvent, User
from .tests import PASSWORD, AccountFixture
from .tokens import password_reset_token

NEW_PASSWORD = "Fictional-new-passphrase-917!"


def code_at(secret, offset=0):
    return totp_code(secret, int(time.time() // 30) + offset)


def wrong_code(secret):
    valid = {code_at(secret, offset) for offset in (-1, 0, 1)}
    for candidate in ("000000", "111111", "222222", "333333"):
        if candidate not in valid:
            return candidate
    raise AssertionError("unreachable")


class MfaFixture(AccountFixture):
    def enroll_directly(self, user):
        """Enable MFA without the UI; return (secret, recovery_codes)."""
        from .mfa import generate_recovery_codes

        secret = generate_secret()
        user.mfa_secret_ciphertext = encrypt_secret(user, secret)
        user.mfa_enabled_at = timezone.now()
        user.mfa_last_counter = int(time.time() // 30) - 2
        user.save(update_fields=["mfa_secret_ciphertext", "mfa_enabled_at", "mfa_last_counter"])
        codes = generate_recovery_codes(user)
        user.refresh_from_db()
        return secret, codes

    def login(self, client, user, password=PASSWORD, next_url=None):
        data = {"username": user.email, "password": password}
        if next_url:
            data["next"] = next_url
        return client.post(reverse("login"), data)

    def enroll_via_ui(self, client, user):
        client.force_login(user)
        response = client.post(reverse("accounts:mfa-enroll"), {"password": PASSWORD})
        self.assertEqual(response.status_code, 200)
        match = re.search(rb"Secret key:</strong> <code>([A-Z2-7 ]+)</code>", response.content)
        self.assertIsNotNone(match)
        secret = match.group(1).decode().replace(" ", "")
        self.assertIn(b"otpauth://totp/Care%20Bridge", response.content)
        response = client.post(reverse("accounts:mfa-enroll-confirm"), {"code": code_at(secret)})
        self.assertEqual(response.status_code, 200)
        codes = re.findall(rb"<li><code>([A-Z0-9-]+)</code></li>", response.content)
        self.assertEqual(len(codes), 10)
        return secret, [code.decode() for code in codes]


class EnrollmentTests(MfaFixture):
    def test_enrollment_requires_password_and_valid_code_and_encrypts_secret(self):
        self.client.force_login(self.doctor)
        bad = self.client.post(reverse("accounts:mfa-enroll"), {"password": "wrong-password"})
        self.assertEqual(bad.status_code, 400)
        self.doctor.refresh_from_db()
        self.assertFalse(self.doctor.mfa_pending_secret_ciphertext)

        response = self.client.post(reverse("accounts:mfa-enroll"), {"password": PASSWORD})
        self.assertEqual(response.status_code, 200)
        secret = (
            re.search(rb"Secret key:</strong> <code>([A-Z2-7 ]+)</code>", response.content)
            .group(1)
            .decode()
            .replace(" ", "")
        )
        self.doctor.refresh_from_db()
        self.assertFalse(self.doctor.mfa_enabled)
        self.assertNotIn(secret, self.doctor.mfa_pending_secret_ciphertext)
        self.assertEqual(
            decrypt_secret(self.doctor, self.doctor.mfa_pending_secret_ciphertext), secret
        )

        bad_code = self.client.post(
            reverse("accounts:mfa-enroll-confirm"), {"code": wrong_code(secret)}
        )
        self.assertEqual(bad_code.status_code, 400)
        self.assertNotIn(secret.encode(), bad_code.content)
        self.doctor.refresh_from_db()
        self.assertFalse(self.doctor.mfa_enabled)

        ok = self.client.post(reverse("accounts:mfa-enroll-confirm"), {"code": code_at(secret)})
        self.assertEqual(ok.status_code, 200)
        self.doctor.refresh_from_db()
        self.assertTrue(self.doctor.mfa_enabled)
        self.assertNotIn(secret, self.doctor.mfa_secret_ciphertext)
        self.assertEqual(decrypt_secret(self.doctor, self.doctor.mfa_secret_ciphertext), secret)
        self.assertTrue(
            MfaAuditEvent.objects.filter(
                user=self.doctor, event=MfaAuditEvent.Event.ENROLLED
            ).exists()
        )
        # The enrolling session is verified and can use the app.
        self.assertEqual(self.client.get(reverse("care:case-list")).status_code, 200)

    def test_enrollment_page_shows_qr_code_and_manual_key_privately(self):
        self.client.force_login(self.doctor)
        response = self.client.post(reverse("accounts:mfa-enroll"), {"password": PASSWORD})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        secret = (
            re.search(rb"Secret key:</strong> <code>([A-Z2-7 ]+)</code>", response.content)
            .group(1)
            .decode()
            .replace(" ", "")
        )
        # Inline SVG QR with an accessible name, manual key kept as fallback.
        self.assertIn(b'class="mfa-qr"', response.content)
        self.assertIn(b'role="img"', response.content)
        self.assertIn(b'aria-label="QR code for authenticator app setup"', response.content)
        self.assertIn(b"Enter a setup key", response.content)
        # The QR on the page encodes exactly this user's provisioning URI.
        expected = provisioning_qr_svg(provisioning_uri(self.doctor, secret))
        self.assertIn(expected.encode(), response.content)
        # The secret never appears in a URL-bearing attribute or external image.
        for attr in re.findall(rb'(?:href|src)="([^"]*)"', response.content):
            self.assertNotIn(secret.encode(), attr)
            self.assertNotIn(b"otpauth", attr)
        self.assertNotIn(b"<img", response.content)
        qr_segment = response.content.split(b'class="mfa-qr"')[1].split(b"</div>")[0]
        self.assertNotIn(b"<script", qr_segment)
        self.assertNotIn(b"http://", qr_segment.replace(b"http://www.w3.org/2000/svg", b""))
        self.assertNotIn(b"https://", qr_segment)

    def test_qr_helper_is_deterministic_and_uri_specific(self):
        import segno

        uri = provisioning_uri(self.doctor, "JBSWY3DPEHPK3PXP")
        svg = provisioning_qr_svg(uri)
        self.assertEqual(svg, provisioning_qr_svg(uri))
        other = provisioning_qr_svg(provisioning_uri(self.doctor, generate_secret()))
        self.assertNotEqual(svg, other)
        # Structure matches segno's matrix for the same URI (scale 4, border 4).
        matrix = segno.make(uri, error="m").matrix
        size = (len(matrix) + 8) * 4
        self.assertIn(f'width="{size}" height="{size}"', svg)
        self.assertIn('fill="#fff"', svg)
        self.assertIn('stroke="#000"', svg)
        with self.assertRaises(ValueError):
            provisioning_qr_svg("https://example.test/?secret=JBSWY3DPEHPK3PXP")

    def test_qr_enrollment_unavailable_to_anonymous_and_pending_mfa(self):
        anonymous = self.client.post(reverse("accounts:mfa-enroll"), {"password": PASSWORD})
        self.assertEqual(anonymous.status_code, 302)
        self.assertIn(reverse("login"), anonymous["Location"])
        self.assertNotIn(b"mfa-qr", anonymous.content)

        self.enroll_directly(self.doctor)
        self.login(self.client, self.doctor)  # now pending MFA
        pending = self.client.post(reverse("accounts:mfa-enroll"), {"password": PASSWORD})
        self.assertEqual(pending.status_code, 302)
        self.assertIn(reverse("accounts:mfa-challenge"), pending["Location"])
        self.assertNotIn(b"mfa-qr", pending.content)

    def test_enrollment_code_cannot_be_replayed_at_login(self):
        secret, _codes = self.enroll_via_ui(self.client, self.doctor)
        enrollment_code = code_at(secret)
        self.client.post(reverse("logout"))
        response = self.login(self.client, self.doctor)
        self.assertIn(reverse("accounts:mfa-challenge"), response["Location"])
        replay = self.client.post(reverse("accounts:mfa-challenge"), {"code": enrollment_code})
        self.assertEqual(replay.status_code, 400)
        self.assertEqual(self.client.get(reverse("care:case-list")).status_code, 302)

    def test_missing_key_fails_closed_for_enrollment_but_not_plain_login(self):
        with override_settings(MFA_SECRET_KEY=""):
            self.client.force_login(self.doctor)
            response = self.client.post(reverse("accounts:mfa-enroll"), {"password": PASSWORD})
            self.assertEqual(response.status_code, 400)
            self.doctor.refresh_from_db()
            self.assertFalse(self.doctor.mfa_pending_secret_ciphertext)
            self.client.post(reverse("logout"))
            cache.clear()
            response = self.login(self.client, self.doctor)
            self.assertRedirects(response, reverse("care:case-list"))


class ChallengeTests(MfaFixture):
    def test_pending_session_is_isolated_from_app_and_owner(self):
        secret, _codes = self.enroll_directly(self.doctor)
        response = self.login(self.client, self.doctor)
        self.assertIn(reverse("accounts:mfa-challenge"), response["Location"])
        blocked = [
            reverse("care:case-list"),
            reverse("care:case-create"),
            reverse("care:case-detail", args=[uuid.uuid4()]),
            reverse("care:document-download", args=[uuid.uuid4()]),
            reverse("care:video", args=[uuid.uuid4()]),
            reverse("accounts:links"),
            reverse("accounts:security"),
            "/owner/",
            "/owner/accounts/user/",
        ]
        for url in blocked:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn(reverse("accounts:mfa-challenge"), response["Location"])
        # Challenge itself and sign-out remain reachable.
        self.assertEqual(self.client.get(reverse("accounts:mfa-challenge")).status_code, 200)
        ok = self.client.post(reverse("accounts:mfa-challenge"), {"code": code_at(secret)})
        self.assertRedirects(ok, reverse("care:case-list"))
        self.assertEqual(self.client.get(reverse("care:case-list")).status_code, 200)

    def test_wrong_expired_and_replayed_codes_rejected_drift_accepted(self):
        secret, _codes = self.enroll_directly(self.doctor)
        self.login(self.client, self.doctor)
        for code in (wrong_code(secret), code_at(secret, -5)):
            response = self.client.post(reverse("accounts:mfa-challenge"), {"code": code})
            self.assertEqual(response.status_code, 400)
        # One step of drift is accepted...
        drifted = code_at(secret, -1)
        ok = self.client.post(reverse("accounts:mfa-challenge"), {"code": drifted})
        self.assertEqual(ok.status_code, 302)
        # ...but the same code is a replay at the next sign-in.
        self.client.post(reverse("logout"))
        cache.clear()
        self.login(self.client, self.doctor)
        replay = self.client.post(reverse("accounts:mfa-challenge"), {"code": drifted})
        self.assertEqual(replay.status_code, 400)
        # A future-step code is also within drift and works once.
        future = code_at(secret, 1)
        ok = self.client.post(reverse("accounts:mfa-challenge"), {"code": future})
        self.assertEqual(ok.status_code, 302)

    def test_challenge_is_throttled(self):
        secret, _codes = self.enroll_directly(self.doctor)
        self.login(self.client, self.doctor)
        cache.clear()
        for _ in range(8):
            response = self.client.post(
                reverse("accounts:mfa-challenge"), {"code": wrong_code(secret)}
            )
            self.assertEqual(response.status_code, 400)
        blocked = self.client.post(reverse("accounts:mfa-challenge"), {"code": code_at(secret)})
        self.assertEqual(blocked.status_code, 429)

    def test_recovery_code_single_use_and_hashed_at_rest(self):
        secret, codes = self.enroll_via_ui(self.client, self.doctor)
        self.doctor.refresh_from_db()
        stored = list(self.doctor.mfa_recovery_codes.values_list("code_hash", flat=True))
        self.assertEqual(len(stored), 10)
        for code in codes:
            self.assertNotIn(code, stored)
            self.assertNotIn(code.replace("-", ""), stored)
        self.client.post(reverse("logout"))
        cache.clear()
        self.login(self.client, self.doctor)
        ok = self.client.post(reverse("accounts:mfa-challenge"), {"code": codes[0]})
        self.assertEqual(ok.status_code, 302)
        self.client.post(reverse("logout"))
        cache.clear()
        self.login(self.client, self.doctor)
        reuse = self.client.post(reverse("accounts:mfa-challenge"), {"code": codes[0]})
        self.assertEqual(reuse.status_code, 400)
        # Another unused code still works, typed without hyphens.
        ok = self.client.post(
            reverse("accounts:mfa-challenge"), {"code": codes[1].replace("-", "").lower()}
        )
        self.assertEqual(ok.status_code, 302)

    def test_missing_key_blocks_totp_but_recovery_code_still_works(self):
        _secret, codes = self.enroll_directly(self.doctor)
        secret = _secret
        self.client.post(reverse("logout"))
        with override_settings(MFA_SECRET_KEY=""):
            cache.clear()
            self.login(self.client, self.doctor)
            response = self.client.post(
                reverse("accounts:mfa-challenge"), {"code": code_at(secret)}
            )
            self.assertEqual(response.status_code, 400)
            self.assertIn(b"recovery code", response.content)
            ok = self.client.post(reverse("accounts:mfa-challenge"), {"code": codes[0]})
            self.assertEqual(ok.status_code, 302)

    def test_password_reset_does_not_bypass_mfa(self):
        secret, _codes = self.enroll_directly(self.doctor)
        url = reverse(
            "accounts:password-reset-confirm",
            kwargs={
                "uid": urlsafe_base64_encode(force_bytes(self.doctor.pk)),
                "token": password_reset_token(self.doctor),
            },
        )
        response = self.client.post(url, {"password1": NEW_PASSWORD, "password2": NEW_PASSWORD})
        self.assertRedirects(response, reverse("login"))
        cache.clear()
        response = self.login(self.client, self.doctor, password=NEW_PASSWORD)
        self.assertIn(reverse("accounts:mfa-challenge"), response["Location"])
        self.assertEqual(self.client.get(reverse("care:case-list")).status_code, 302)
        ok = self.client.post(reverse("accounts:mfa-challenge"), {"code": code_at(secret)})
        self.assertEqual(ok.status_code, 302)

    def test_non_mfa_user_logs_in_normally_when_not_required(self):
        response = self.login(self.client, self.staff)
        self.assertRedirects(response, reverse("care:case-list"))
        self.assertEqual(self.client.get(reverse("care:case-list")).status_code, 200)


class RequiredPolicyTests(MfaFixture):
    @override_settings(MFA_REQUIRED=True)
    def test_required_forces_enrollment_before_app_access(self):
        response = self.login(self.client, self.staff)
        self.assertIn(reverse("accounts:security"), response["Location"])
        for url in (reverse("care:case-list"), reverse("accounts:links")):
            blocked = self.client.get(url)
            self.assertEqual(blocked.status_code, 302)
            self.assertIn(reverse("accounts:security"), blocked["Location"])
        self.assertEqual(self.client.get(reverse("accounts:security")).status_code, 200)
        # Enrolling (password + code) unlocks the app.
        response = self.client.post(reverse("accounts:mfa-enroll"), {"password": PASSWORD})
        secret = (
            re.search(rb"Secret key:</strong> <code>([A-Z2-7 ]+)</code>", response.content)
            .group(1)
            .decode()
            .replace(" ", "")
        )
        ok = self.client.post(reverse("accounts:mfa-enroll-confirm"), {"code": code_at(secret)})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.client.get(reverse("care:case-list")).status_code, 200)


class DisableAndRegenerateTests(MfaFixture):
    def test_disable_requires_password_and_code_and_signs_out_other_sessions(self):
        secret, codes = self.enroll_via_ui(self.client, self.doctor)
        other = Client()
        cache.clear()
        self.login(other, self.doctor)
        ok = other.post(reverse("accounts:mfa-challenge"), {"code": codes[0]})
        self.assertEqual(ok.status_code, 302)
        self.assertEqual(other.get(reverse("care:case-list")).status_code, 200)

        cache.clear()
        bad = self.client.post(
            reverse("accounts:mfa-disable"),
            {"password": "wrong-password", "code": code_at(secret, 1)},
        )
        self.assertEqual(bad.status_code, 400)
        bad = self.client.post(
            reverse("accounts:mfa-disable"),
            {"password": PASSWORD, "code": wrong_code(secret)},
        )
        self.assertEqual(bad.status_code, 400)
        self.doctor.refresh_from_db()
        self.assertTrue(self.doctor.mfa_enabled)

        ok = self.client.post(
            reverse("accounts:mfa-disable"),
            {"password": PASSWORD, "code": code_at(secret, 1)},
        )
        self.assertRedirects(ok, reverse("accounts:security"))
        self.doctor.refresh_from_db()
        self.assertFalse(self.doctor.mfa_enabled)
        self.assertEqual(self.doctor.mfa_recovery_codes.count(), 0)
        self.assertTrue(
            MfaAuditEvent.objects.filter(
                user=self.doctor, event=MfaAuditEvent.Event.DISABLED
            ).exists()
        )
        # Other session is signed out; current session keeps working.
        self.assertEqual(other.get(reverse("care:case-list")).status_code, 302)
        self.assertIn(reverse("login"), other.get(reverse("care:case-list"))["Location"])
        self.assertEqual(self.client.get(reverse("care:case-list")).status_code, 200)

    def test_regenerate_replaces_recovery_codes(self):
        secret, codes = self.enroll_via_ui(self.client, self.doctor)
        cache.clear()
        bad = self.client.post(
            reverse("accounts:mfa-regenerate-recovery"),
            {"password": PASSWORD, "code": wrong_code(secret)},
        )
        self.assertEqual(bad.status_code, 400)
        ok = self.client.post(
            reverse("accounts:mfa-regenerate-recovery"),
            {"password": PASSWORD, "code": code_at(secret, 1)},
        )
        self.assertEqual(ok.status_code, 200)
        new_codes = [
            code.decode() for code in re.findall(rb"<li><code>([A-Z0-9-]+)</code></li>", ok.content)
        ]
        self.assertEqual(len(new_codes), 10)
        self.assertTrue(
            MfaAuditEvent.objects.filter(
                user=self.doctor, event=MfaAuditEvent.Event.RECOVERY_REGENERATED
            ).exists()
        )
        self.client.post(reverse("logout"))
        cache.clear()
        self.login(self.client, self.doctor)
        old = self.client.post(reverse("accounts:mfa-challenge"), {"code": codes[0]})
        self.assertEqual(old.status_code, 400)
        new = self.client.post(reverse("accounts:mfa-challenge"), {"code": new_codes[0]})
        self.assertEqual(new.status_code, 302)


class OwnerTests(MfaFixture):
    def make_owner(self):
        return User.objects.create_superuser(
            "owner@example.invalid", PASSWORD, first_name="Fictional Owner"
        )

    def test_superuser_can_enroll_and_owner_login_is_challenged(self):
        owner = self.make_owner()
        secret, _codes = self.enroll_via_ui(self.client, owner)
        self.client.post(reverse("logout"))
        cache.clear()
        # Owner console login path (not the app sign-in view).
        response = self.client.post(
            "/owner/login/",
            {"username": owner.email, "password": PASSWORD, "next": "/owner/"},
        )
        self.assertEqual(response.status_code, 302)
        blocked = self.client.get("/owner/")
        self.assertEqual(blocked.status_code, 302)
        self.assertIn(reverse("accounts:mfa-challenge"), blocked["Location"])
        ok = self.client.post(
            reverse("accounts:mfa-challenge"),
            {"code": code_at(secret, 1), "next": "/owner/"},
        )
        self.assertRedirects(ok, "/owner/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/owner/").status_code, 200)

    def test_owner_reset_is_audited_and_allows_reenrollment(self):
        owner = self.make_owner()
        _secret, codes = self.enroll_directly(self.doctor)
        doctor_client = Client()
        cache.clear()
        self.login(doctor_client, self.doctor)
        ok = doctor_client.post(reverse("accounts:mfa-challenge"), {"code": codes[0]})
        self.assertEqual(ok.status_code, 302)
        self.assertEqual(doctor_client.get(reverse("care:case-list")).status_code, 200)

        self.client.force_login(owner)
        response = self.client.post(
            reverse("admin:accounts_user_changelist"),
            {"action": "reset_mfa", "_selected_action": [str(self.doctor.pk)]},
        )
        self.assertEqual(response.status_code, 302)
        self.doctor.refresh_from_db()
        self.assertFalse(self.doctor.mfa_enabled)
        self.assertEqual(self.doctor.mfa_recovery_codes.count(), 0)
        event = MfaAuditEvent.objects.get(user=self.doctor, event=MfaAuditEvent.Event.OWNER_RESET)
        self.assertEqual(event.actor, owner)
        self.assertTrue(
            LogEntry.objects.filter(
                user=owner, object_id=str(self.doctor.pk), change_message__icontains="MFA"
            ).exists()
        )
        # The doctor's existing session is signed out, password sign-in works,
        # and they can enroll again.
        self.assertEqual(doctor_client.get(reverse("care:case-list")).status_code, 302)
        cache.clear()
        response = self.login(doctor_client, self.doctor)
        self.assertRedirects(response, reverse("care:case-list"))
        self.enroll_via_ui(doctor_client, self.doctor)
        self.doctor.refresh_from_db()
        self.assertTrue(self.doctor.mfa_enabled)


class OwnerBootstrapTests(MfaFixture):
    def test_create_owner_prompts_and_refuses_second_owner(self):
        from unittest import mock

        from django.core.management.base import CommandError

        with mock.patch(
            "accounts.management.commands.create_owner.getpass.getpass",
            side_effect=[PASSWORD, PASSWORD],
        ):
            call_command(
                "create_owner",
                "--email",
                "owner@carebridge.example",
                "--name",
                "Ada Owner",
                stdout=io.StringIO(),
            )
        owner = User.objects.get(email="owner@carebridge.example")
        self.assertTrue(owner.is_superuser)
        self.assertIsNotNone(owner.email_verified_at)
        with self.assertRaises(CommandError):
            call_command(
                "create_owner",
                "--email",
                "second@carebridge.example",
                "--name",
                "Second Owner",
                stdout=io.StringIO(),
            )

    def test_accounts_sign_in_without_mfa_when_not_required(self):
        response = self.client.post(
            reverse("login"),
            {"username": self.staff.email, "password": PASSWORD},
        )
        self.assertRedirects(response, reverse("care:case-list"))
        self.assertEqual(self.client.get(reverse("care:case-list")).status_code, 200)
