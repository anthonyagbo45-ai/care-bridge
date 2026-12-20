"""Landing/sign-in page: motion imagery renders, sign-in still works."""

from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User

PASSWORD = "Landing-Test-Pass-2026!"


class LandingPageTests(TestCase):
    def test_landing_renders_imagery_sections_and_signin_form(self):
        response = self.client.get(reverse("login"))
        self.assertEqual(response.status_code, 200)
        for marker in (
            "img/landing/doctors-hero.svg",
            "img/landing/doctor-video-consult.svg",
            "img/landing/doctor-ward-review.svg",
            "css/landing.css",
            "js/landing.js",
            "Healthcare within reach",
            "BRIDGING THE GAP IN HEALTHCARE",
            "Sign in to Care Bridge",
            "landing-marquee",
            "HOW IT WORKS",
            "PRIVACY",
            'name="username"',
            'name="password"',
            "csrfmiddlewaretoken",
        ):
            self.assertContains(response, marker)
        self.assertNotContains(response, "locum")
        for url_name in (
            "accounts:register",
            "accounts:password-reset",
            "accounts:resend",
        ):
            self.assertContains(response, reverse(url_name))

    def test_landing_assets_exist_and_motion_respects_reduced_motion(self):
        for asset in (
            "img/landing/doctors-hero.svg",
            "img/landing/doctor-video-consult.svg",
            "img/landing/doctor-ward-review.svg",
            "css/landing.css",
            "js/landing.js",
        ):
            self.assertIsNotNone(finders.find(asset), asset)
        css = Path(finders.find("css/landing.css")).read_text()
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn("landing-kenburns", css)
        self.assertIn("landing-marquee", css)
        js = Path(finders.find("js/landing.js")).read_text()
        self.assertIn("prefers-reduced-motion", js)

    def test_landing_has_no_inline_styles_or_external_assets(self):
        response = self.client.get(reverse("login"))
        html = response.content.decode()
        self.assertNotIn('style="', html)
        self.assertNotIn("http://", html.replace("http://127.0.0.1", ""))
        self.assertNotIn("https://", html)
        csp = response["Content-Security-Policy"]
        self.assertIn("style-src 'self'", csp)
        self.assertIn("img-src 'self'", csp)

    def test_signin_still_works_from_landing_page(self):
        user = User.objects.create_user(
            "landing-doctor@example.invalid",
            PASSWORD,
            role=User.Role.DOCTOR,
            email_verified_at=timezone.now(),
            doctor_verified=True,
        )
        bad = self.client.post(
            reverse("login"),
            {"username": user.email, "password": "wrong-password"},
        )
        self.assertEqual(bad.status_code, 200)
        good = self.client.post(
            reverse("login"),
            {"username": user.email, "password": PASSWORD},
        )
        self.assertEqual(good.status_code, 302)
        self.assertTrue(settings.STATIC_URL)
