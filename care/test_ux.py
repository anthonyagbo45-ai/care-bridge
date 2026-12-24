"""Easy-to-use pass: rendered guidance, placeholders and plain language."""

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Hospital, User


class EasyToUseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.hospital = Hospital.objects.create(name="Fictional UX Hospital", is_approved=True)
        cls.staff = User.objects.create_user(
            email="ux-staff@example.test",
            password="Ux-pass-12345!",
            first_name="UX Team",
            role=User.Role.STAFF,
            hospital=cls.hospital,
            email_verified_at=timezone.now(),
        )

    def test_register_page_has_examples_and_autocomplete(self):
        response = self.client.get(reverse("accounts:register"))
        self.assertContains(response, 'autocomplete="name"')
        self.assertContains(response, 'autocomplete="email"')
        self.assertContains(response, 'autocomplete="new-password"')
        self.assertContains(response, "e.g. Amina Bello")
        self.assertContains(response, "Use an email you can open now")

    def test_login_page_has_autocomplete(self):
        response = self.client.get(reverse("login"))
        self.assertContains(response, 'autocomplete="email"')
        self.assertContains(response, 'autocomplete="current-password"')

    def test_new_case_guides_and_uses_numeric_keypads(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("care:case-create"))
        self.assertContains(response, "Fields marked (optional) can be left blank")
        self.assertContains(response, "History (optional)")
        self.assertContains(response, 'inputmode="numeric"')
        self.assertContains(response, 'inputmode="decimal"')
        self.assertContains(response, "What happens next:")
        # No linked doctor in this fixture: guidance instead of a dead end.
        self.assertContains(response, "No doctor is available to send to yet")

    def test_security_page_uses_plain_language(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("accounts:security"))
        self.assertContains(response, "Extra security code (MFA)")

    def test_dark_light_toggle_on_signed_out_and_signed_in_pages(self):
        for url_name in ("login", "accounts:register"):
            response = self.client.get(reverse(url_name))
            self.assertContains(response, "data-theme-toggle")
            self.assertContains(response, "Switch to dark mode")
            self.assertContains(response, "js/theme.js")
            # CSP unchanged: theme script is same-origin, never inline.
            self.assertIn("script-src 'self'", response["Content-Security-Policy"])
            self.assertNotContains(response, "carebridge-theme")
        self.client.force_login(self.staff)
        response = self.client.get(reverse("care:dashboard"))
        self.assertContains(response, "data-theme-toggle")
        self.assertContains(response, "js/theme.js")

    def test_spellcheck_on_free_text_off_on_sensitive_fields(self):
        # Registration: name/hospital get spellcheck, email/password/
        # registration number explicitly do not.
        response = self.client.get(reverse("accounts:register"))
        content = response.content.decode()
        self.assertIn('name="full_name"', content)
        self.assertIn('spellcheck="true"', content)
        self.assertIn('autocorrect="on"', content)
        for field in ("email", "password1", "password2", "registration_number"):
            tag = content.split(f'name="{field}"', 1)[1].split(">", 1)[0]
            self.assertIn('spellcheck="false"', tag, field)
            self.assertIn('autocorrect="off"', tag, field)
        # Login email/password off.
        response = self.client.get(reverse("login"))
        content = response.content.decode()
        for field in ("username", "password"):
            tag = content.split(f'name="{field}"', 1)[1].split(">", 1)[0]
            self.assertIn('spellcheck="false"', tag, field)

    def test_case_form_spellcheck_and_typing_suggestions(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("care:case-create"))
        content = response.content.decode()
        for field in ("presenting_complaint", "history", "allergies", "medications"):
            tag = content.split(f'name="{field}"', 1)[1].split(">", 1)[0]
            self.assertIn('spellcheck="true"', tag, field)
            self.assertIn('autocapitalize="sentences"', tag, field)
        for field in ("patient_reference", "age_years", "systolic_bp", "temperature_c"):
            tag = content.split(f'name="{field}"', 1)[1].split(">", 1)[0]
            self.assertIn('spellcheck="false"', tag, field)
        # Suggestion hooks + same-origin script; CSP intact.
        self.assertContains(response, 'data-suggestions="complaint"')
        self.assertContains(response, 'data-suggestions="allergies"')
        self.assertContains(response, 'data-suggestions="medications"')
        self.assertContains(response, "js/suggestions.js")
        self.assertIn("script-src 'self'", response["Content-Security-Policy"])
