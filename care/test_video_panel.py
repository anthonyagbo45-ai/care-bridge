"""Video consultation reports side panel; synthetic data only."""

import base64
import io
import os
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from accounts.models import Hospital, LocumLink, User

from . import documents
from .models import Case, Report

PASSWORD = "synthetic-test-only-password"


class VideoReportsPanelTests(TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="care-bridge-panel-")
        self.addCleanup(self.directory.cleanup)
        override = override_settings(
            MEDIA_ROOT=self.directory.name,
            REPORT_ROOT_KEY=base64.urlsafe_b64encode(os.urandom(32)).decode(),
            LIVEKIT_URL="",
            LIVEKIT_API_URL="",
            LIVEKIT_API_KEY="",
            LIVEKIT_API_SECRET="",
        )
        override.enable()
        self.addCleanup(override.disable)
        now = timezone.now()
        self.hospital = Hospital.objects.create(name="Fictional panel hospital", is_approved=True)
        self.other_hospital = Hospital.objects.create(name="Other hospital", is_approved=True)
        self.staff = User.objects.create_user(
            "panel-staff@example.invalid",
            PASSWORD,
            role="STAFF",
            hospital=self.hospital,
            email_verified_at=now,
        )
        self.other_staff = User.objects.create_user(
            "panel-other@example.invalid",
            PASSWORD,
            role="STAFF",
            hospital=self.other_hospital,
            email_verified_at=now,
        )
        self.doctor = User.objects.create_user(
            "panel-doctor@example.invalid",
            PASSWORD,
            role="DOCTOR",
            doctor_verified=True,
            email_verified_at=now,
        )
        self.other_doctor = User.objects.create_user(
            "panel-outsider@example.invalid",
            PASSWORD,
            role="DOCTOR",
            doctor_verified=True,
            email_verified_at=now,
        )
        self.link = LocumLink.objects.create(
            hospital=self.hospital,
            doctor=self.doctor,
            invited_by=self.staff,
            state="ACTIVE",
            accepted_at=now,
        )
        self.case = Case.objects.create(
            hospital=self.hospital,
            created_by=self.staff,
            doctor=self.doctor,
            patient_name="Fictional panel patient",
            patient_reference="PANEL-001",
            age_years=52,
            presenting_complaint="Fictional panel complaint",
            systolic_bp=128,
            diastolic_bp=82,
            pulse_bpm=76,
            respiratory_rate=18,
            temperature_c="37.2",
            spo2_percent="97.0",
            review_mode="VIDEO",
            status="IN_REVIEW",
            accepted_at=now,
            consent_at=now,
            consent_method="VERBAL",
            consent_party="PATIENT",
            video_consent_at=now,
        )
        self.reports = {}
        for state in ("CLEAN", "PENDING", "UNAVAILABLE", "REJECTED"):
            self.reports[state] = Report.objects.create(
                case=self.case,
                uploaded_by=self.staff,
                display_name=f"{state.lower()}-result.pdf",
                detected_type="PDF",
                size_bytes=2048,
                digest="0" * 64,
                state=state,
            )

    def video_url(self):
        return reverse("care:video", args=[self.case.pk])

    def test_panel_shows_summary_vitals_and_reports_for_both_roles(self):
        for user in (self.staff, self.doctor):
            with self.subTest(user=user.email):
                self.client.force_login(user)
                page = self.client.get(self.video_url())
                self.assertEqual(page.status_code, 200)
                for text in (
                    "Patient summary",
                    "Fictional panel patient",
                    "PANEL-001",
                    "52 years old",
                    "Fictional panel complaint",
                    "128/82",
                    "Reports and test results",
                    "clean-result.pdf",
                    "Scan passed",
                    "View in panel",
                    "report-preview-frame",
                    "js/report-panel.js",
                    # Panel is present even though LiveKit is unconfigured.
                    "Video is not configured",
                ):
                    self.assertContains(page, text)
                clean = self.reports["CLEAN"]
                self.assertContains(page, reverse("care:document-preview", args=[clean.pk]))
                self.assertContains(page, reverse("care:document-download", args=[clean.pk]))

    def test_non_clean_reports_are_blocked_without_links(self):
        self.client.force_login(self.doctor)
        page = self.client.get(self.video_url())
        for state, label in (
            ("PENDING", "Waiting for malware scan"),
            ("UNAVAILABLE", "Scanner unavailable"),
            ("REJECTED", "File rejected"),
        ):
            with self.subTest(state=state):
                self.assertContains(page, f"{state.lower()}-result.pdf")
                self.assertContains(page, label)
                report = self.reports[state]
                self.assertNotContains(page, reverse("care:document-preview", args=[report.pk]))
                self.assertNotContains(page, reverse("care:document-download", args=[report.pk]))

    def test_unauthorized_users_cannot_see_panel(self):
        for user in (self.other_staff, self.other_doctor):
            with self.subTest(user=user.email):
                self.client.force_login(user)
                page = self.client.get(self.video_url())
                self.assertIn(page.status_code, (403, 404))
                self.assertNotContains(
                    page, "Fictional panel patient", status_code=page.status_code
                )
                self.assertNotContains(page, "clean-result.pdf", status_code=page.status_code)

    def test_withdrawn_consent_and_revoked_link_hide_panel_from_doctor(self):
        self.client.force_login(self.doctor)
        Case.objects.filter(pk=self.case.pk).update(
            consent_withdrawn_at=timezone.now(),
            consent_withdrawal_method="VERBAL",
            consent_withdrawal_party="PATIENT",
        )
        page = self.client.get(self.video_url())
        self.assertIn(page.status_code, (403, 404))
        self.assertNotContains(page, "Fictional panel patient", status_code=page.status_code)

        Case.objects.filter(pk=self.case.pk).update(consent_withdrawn_at=None)
        LocumLink.objects.filter(pk=self.link.pk).update(state="REVOKED")
        page = self.client.get(self.video_url())
        self.assertIn(page.status_code, (403, 404))
        self.assertNotContains(page, "clean-result.pdf", status_code=page.status_code)

    def test_preview_endpoint_authorizes_and_keeps_csp(self):
        content = io.BytesIO()
        Image.new("RGB", (4, 4), "white").save(content, format="PNG")
        report = documents.upload_report(
            self.staff.pk,
            self.case.pk,
            SimpleUploadedFile("panel-scan.png", content.getvalue(), "image/png"),
        )
        Report.objects.filter(pk=report.pk).update(state=Report.State.CLEAN)
        preview_url = reverse("care:document-preview", args=[report.pk])

        self.client.force_login(self.other_doctor)
        self.assertIn(self.client.get(preview_url).status_code, (403, 404, 409))

        self.client.force_login(self.doctor)
        response = self.client.get(preview_url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("frame-ancestors 'self'", response["Content-Security-Policy"])
        self.assertIn("sandbox", response["Content-Security-Policy"])
        b"".join(response.streaming_content)

        # The video page CSP permits same-origin framing via default-src.
        page = self.client.get(self.video_url())
        self.assertIn("default-src 'self'", page["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", page["Content-Security-Policy"])

    def test_pending_mfa_cannot_open_video_panel(self):
        User.objects.filter(pk=self.doctor.pk).update(
            mfa_enabled_at=timezone.now(), mfa_secret_ciphertext="synthetic"
        )
        self.client.force_login(self.doctor)
        page = self.client.get(self.video_url())
        self.assertEqual(page.status_code, 302)
        self.assertIn("mfa", page.url.lower())
