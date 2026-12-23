"""Live translation: mocked providers only; no real audio or keys."""

import json
import secrets
from unittest.mock import patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Hospital, LocumLink, User
from care import translation
from care.models import Case, CaseEvent, VideoSession

AUDIO = b"\x1aE\xdf\xa3" + b"synthetic-audio" * 200


class TranslationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.enterContext(
            self.settings(
                LIVEKIT_URL="wss://media.example.invalid",
                LIVEKIT_API_URL="https://media.example.invalid",
                LIVEKIT_API_KEY="synthetic-media-key",
                LIVEKIT_API_SECRET=secrets.token_urlsafe(48),
                LIVEKIT_EXPLICIT_ROOMS_CONFIRMED=True,
                TRANSLATION_STT_PROVIDER="elevenlabs",
                ELEVENLABS_API_KEY="synthetic-elevenlabs-key",
                ELEVENLABS_STT_MODEL="scribe_v2",
                INTRON_API_KEY="synthetic-intron-key",
                TRANSLATION_MT_BASE_URL="https://mt.example.invalid/v1",
                TRANSLATION_MT_API_KEY="synthetic-mt-key",
                TRANSLATION_MT_MODEL="synthetic-model",
            )
        )
        self.hospital = Hospital.objects.create(name="Fictional clinic", is_approved=True)
        self.other_hospital = Hospital.objects.create(name="Other clinic", is_approved=True)
        self.staff = User.objects.create_user(
            "translate-staff@example.invalid",
            "synthetic-test-only-password",
            role="STAFF",
            hospital=self.hospital,
            email_verified_at=timezone.now(),
        )
        self.nurse = User.objects.create_user(
            "translate-nurse@example.invalid",
            "synthetic-test-only-password",
            role="NURSE",
            hospital=self.hospital,
            email_verified_at=timezone.now(),
            nurse_verified=True,
        )
        self.other_staff = User.objects.create_user(
            "translate-other@example.invalid",
            "synthetic-test-only-password",
            role="STAFF",
            hospital=self.other_hospital,
            email_verified_at=timezone.now(),
        )
        self.doctor = User.objects.create_user(
            "translate-doctor@example.invalid",
            "synthetic-test-only-password",
            role="DOCTOR",
            doctor_verified=True,
            email_verified_at=timezone.now(),
        )
        self.outsider = User.objects.create_user(
            "translate-outsider@example.invalid",
            "synthetic-test-only-password",
            role="DOCTOR",
            doctor_verified=True,
            email_verified_at=timezone.now(),
        )
        LocumLink.objects.create(
            hospital=self.hospital,
            doctor=self.doctor,
            invited_by=self.staff,
            state="ACTIVE",
            accepted_at=timezone.now(),
        )
        self.case = Case.objects.create(
            hospital=self.hospital,
            created_by=self.staff,
            bedside_nurse=self.nurse,
            doctor=self.doctor,
            patient_name="Fictional translation patient",
            age_years=40,
            presenting_complaint="Synthetic complaint",
            review_mode="VIDEO",
            status="IN_REVIEW",
            accepted_at=timezone.now(),
            consent_at=timezone.now(),
            consent_method="VERBAL",
            consent_party="PATIENT",
            video_consent_at=timezone.now(),
        )
        self.session = VideoSession.objects.create(
            case=self.case, started_by=self.doctor, room_name="lb-synthetic"
        )
        self.url = reverse("care:video-translate", args=[self.case.pk])

    def post(self, user=None, language="ha", audio=AUDIO, content_type="audio/webm"):
        self.client.force_login(user or self.nurse)
        return self.client.post(
            self.url,
            {
                "language": language,
                "audio": SimpleUploadedFile("chunk.webm", audio, content_type=content_type),
            },
        )

    def mock_providers(self, stt_payload=None, mt_text="My head has hurt for two days."):
        calls = []

        def fake_post(url, body, headers):
            calls.append((url, body, headers))
            if "elevenlabs" in url or "intron" in url:
                return 200, stt_payload or {
                    "text": "Kaina yana ciwo tun kwana biyu.",
                    "language_code": "ha",
                }
            return 200, {"choices": [{"message": {"content": mt_text}}]}

        return patch.object(translation, "_http_post", side_effect=fake_post), calls

    def test_happy_path_elevenlabs_then_translation(self):
        mock, calls = self.mock_providers()
        with mock:
            response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "language": "ha",
                "original": "Kaina yana ciwo tun kwana biyu.",
                "english": "My head has hurt for two days.",
            },
        )
        stt_url, stt_body, stt_headers = calls[0]
        self.assertEqual(stt_url, translation.ELEVENLABS_STT_URL)
        self.assertEqual(stt_headers["xi-api-key"], "synthetic-elevenlabs-key")
        self.assertIn(b'name="model_id"', stt_body)
        self.assertIn(b"scribe_v2", stt_body)
        self.assertIn(b'name="language_code"', stt_body)
        mt_url, mt_body, mt_headers = calls[1]
        self.assertEqual(mt_url, "https://mt.example.invalid/v1/chat/completions")
        self.assertEqual(mt_headers["Authorization"], "Bearer synthetic-mt-key")
        prompt = json.loads(mt_body)["messages"][0]["content"]
        self.assertIn("Preserve every number, dosage", prompt)
        # Keys and patient identity never leave in provider payloads/URLs.
        self.assertNotIn(self.case.patient_name.encode(), stt_body + mt_body)
        # Audit records use + language only, never the transcript.
        event = CaseEvent.objects.get(event="TRANSLATION_USED")
        self.assertEqual(event.actor, self.nurse)
        self.assertEqual(event.detail, "ha")
        self.assertNotIn("Kaina", event.detail)

    def test_intron_provider_and_auto_detect_rejected(self):
        mock, calls = self.mock_providers(stt_payload={"data": {"transcript": "Ori mi n dun mi."}})
        with self.settings(TRANSLATION_STT_PROVIDER="intron"), mock:
            response = self.post(language="yo")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["language"], "yo")
            url, body, headers = calls[0]
            self.assertEqual(url, translation.INTRON_STT_URL)
            self.assertEqual(headers["Authorization"], "Bearer synthetic-intron-key")
            self.assertIn(b'name="use_language_asr_input"', body)
            self.assertIn(b"\r\n\r\nyo\r\n", body)
            rejected = self.post(language="auto")
            self.assertEqual(rejected.status_code, 400)
            self.assertIn("Choose the spoken language", rejected.json()["error"])

    def test_english_skips_translation_step(self):
        mock, calls = self.mock_providers(
            stt_payload={"text": "I feel dizzy.", "language_code": "en"}
        )
        with mock:
            response = self.post(language="auto")
        self.assertEqual(response.json()["english"], "I feel dizzy.")
        self.assertEqual(len(calls), 1)

    def test_silence_is_empty_caption_not_error(self):
        mock, calls = self.mock_providers(stt_payload={"text": "", "language_code": "ha"})
        with mock:
            response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["english"], "")
        self.assertEqual(len(calls), 1)
        self.assertFalse(CaseEvent.objects.filter(event="TRANSLATION_USED").exists())

    def test_not_configured_is_503_with_setup_message(self):
        with self.settings(TRANSLATION_STT_PROVIDER="", ELEVENLABS_API_KEY=""):
            self.assertFalse(translation.configured())
            response = self.post()
        self.assertEqual(response.status_code, 503)
        self.assertIn("TRANSLATION_STT_PROVIDER", response.json()["error"])

    def test_provider_failure_is_generic_502(self):
        with patch.object(
            translation,
            "_http_post",
            side_effect=translation.TranslationError(translation.PROVIDER_MESSAGE),
        ):
            response = self.post()
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("synthetic", response.json()["error"])

    def test_http_layer_discards_provider_error_payload(self):
        import io
        import urllib.error

        error = urllib.error.HTTPError(
            "https://api.elevenlabs.io", 422, "Unprocessable", {}, io.BytesIO(b"secret-detail")
        )
        with patch.object(translation.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(translation.TranslationError) as caught:
                translation._http_post("https://api.elevenlabs.io/x", b"{}", {})
        self.assertNotIn("secret-detail", str(caught.exception))

    def test_outsiders_and_other_hospital_blocked(self):
        mock, calls = self.mock_providers()
        with mock:
            for user in (self.outsider, self.other_staff):
                response = self.post(user=user)
                self.assertEqual(response.status_code, 403)
        self.assertEqual(calls, [])

    def test_doctor_may_also_send_chunks(self):
        mock, _calls = self.mock_providers()
        with mock:
            response = self.post(user=self.doctor)
        self.assertEqual(response.status_code, 200)

    def test_consent_withdrawal_and_cancellation_block(self):
        mock, calls = self.mock_providers()
        self.case.consent_withdrawn_at = timezone.now()
        self.case.save(update_fields=["consent_withdrawn_at"])
        with mock:
            self.assertEqual(self.post().status_code, 403)
            self.assertEqual(self.post(user=self.doctor).status_code, 403)
        self.case.consent_withdrawn_at = None
        self.case.status = "CANCELLED"
        self.case.save(update_fields=["consent_withdrawn_at", "status"])
        with mock:
            self.assertEqual(self.post().status_code, 403)
        self.assertEqual(calls, [])

    def test_no_active_call_blocks_translation(self):
        self.session.ended_at = timezone.now()
        self.session.save(update_fields=["ended_at"])
        mock, calls = self.mock_providers()
        with mock:
            response = self.post()
        self.assertEqual(response.status_code, 502)
        self.assertIn("Join the video call first", response.json()["error"])
        self.assertEqual(calls, [])

    def test_bad_type_oversize_and_bad_language_rejected(self):
        mock, calls = self.mock_providers()
        with mock:
            self.assertEqual(self.post(content_type="text/plain").status_code, 400)
            big = b"x" * (translation.MAX_AUDIO_BYTES + 1)
            self.assertEqual(self.post(audio=big).status_code, 400)
            self.assertEqual(self.post(language="fr").status_code, 400)
            self.assertEqual(self.post(audio=b"").status_code, 400)
        self.assertEqual(calls, [])

    def test_rate_limit(self):
        mock, _calls = self.mock_providers()
        with mock:
            for _ in range(translation.RATE_LIMIT):
                self.assertEqual(self.post().status_code, 200)
            response = self.post()
        self.assertEqual(response.status_code, 429)

    def test_audit_once_per_window_and_no_transcript_anywhere(self):
        mock, _calls = self.mock_providers()
        with mock, self.assertLogs(level="WARNING") as logs:
            self.post()
            self.post()
            # Force a warning log line to exist for assertLogs.
            import logging

            logging.getLogger("care.test").warning("marker")
        self.assertEqual(CaseEvent.objects.filter(event="TRANSLATION_USED").count(), 1)
        self.assertNotIn("Kaina", "\n".join(logs.output))

    def test_video_page_panel_and_assets(self):
        self.client.force_login(self.doctor)
        response = self.client.get(reverse("care:video", args=[self.case.pk]))
        self.assertContains(response, "Live translation")
        self.assertContains(response, "Hausa")
        self.assertContains(response, "Nigerian Pidgin")
        self.assertContains(response, "verify critical details")
        self.assertContains(response, "consented to live translation")
        self.assertContains(response, "js/translation.js")
        self.assertContains(response, self.url)
        self.assertNotContains(response, "synthetic-elevenlabs-key")
        self.assertNotContains(response, "synthetic-mt-key")

    def test_video_page_shows_not_configured_notice(self):
        self.client.force_login(self.doctor)
        with self.settings(TRANSLATION_MT_API_KEY=""):
            response = self.client.get(reverse("care:video", args=[self.case.pk]))
        self.assertContains(response, "Live translation is not configured")
        self.assertNotContains(response, 'id="translation-toggle"')

    def test_anonymous_blocked(self):
        response = self.client.post(
            self.url,
            {
                "language": "ha",
                "audio": SimpleUploadedFile("chunk.webm", AUDIO, content_type="audio/webm"),
            },
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(response.status_code, 401)
