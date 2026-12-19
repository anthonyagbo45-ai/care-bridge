"""Privacy-safe email notifications; fictional records only."""

from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Hospital, LocumLink, User

from .models import Case, NotificationOutbox
from .notifications import MAX_ATTEMPTS, queue_notification, send_pending
from .services import (
    add_correction,
    create_case,
    finalize_response,
    perform_action,
    withdraw_consent,
)

Kind = NotificationOutbox.Kind
State = NotificationOutbox.State


class NotificationFixture(TestCase):
    password = "Fictional-test-passphrase-704!"

    def setUp(self):
        cache.clear()
        mail.outbox = []
        self.hospital = Hospital.objects.create(name="Fictional Cedar", is_approved=True)
        self.staff = User.objects.create_user(
            email="cedar@example.test",
            password=self.password,
            role=User.Role.STAFF,
            hospital=self.hospital,
            email_verified_at=timezone.now(),
        )
        self.colleague = User.objects.create_user(
            email="colleague@example.test",
            password=self.password,
            role=User.Role.STAFF,
            hospital=self.hospital,
            email_verified_at=timezone.now(),
        )
        self.doctor = User.objects.create_user(
            email="doctor@example.test",
            password=self.password,
            role=User.Role.DOCTOR,
            email_verified_at=timezone.now(),
            doctor_verified=True,
        )
        LocumLink.objects.create(
            hospital=self.hospital,
            doctor=self.doctor,
            invited_by=self.staff,
            state=LocumLink.State.ACTIVE,
            accepted_at=timezone.now(),
        )

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def new_case(self, **overrides):
        data = {
            "doctor": self.doctor,
            "patient_name": "Fictional Adult",
            "patient_reference": "SYNTHETIC-42",
            "age_years": 42,
            "presenting_complaint": "Fictional secret complaint.",
            "history": "",
            "allergies": "",
            "medications": "",
            "systolic_bp": 120,
            "diastolic_bp": 80,
            "pulse_bpm": 75,
            "respiratory_rate": 16,
            "temperature_c": "36.8",
            "spo2_percent": "98.0",
            "review_mode": Case.ReviewMode.TEXT,
            "consent_method": Case.ConsentMethod.VERBAL,
            "consent_party": Case.ConsentParty.PATIENT,
            "consent_confirmed": True,
            "video_consent": False,
        }
        data.update(overrides)
        return create_case(self.staff.pk, data)

    def rows(self, kind=None):
        qs = NotificationOutbox.objects.all()
        return qs.filter(kind=kind) if kind else qs

    def only(self, kind):
        return self.rows(kind).get()

    def respond(self, case):
        perform_action(self.doctor.pk, case.pk, "accept")
        finalize_response(
            self.doctor.pk,
            case.pk,
            {
                "assessment": "Fictional assessment.",
                "recommendations": "Fictional recommendations.",
                "follow_up": "",
                "escalation": "",
                "current_password": self.password,
                "attestation": True,
            },
        )


class QueueingTests(NotificationFixture):
    def test_new_case_queues_one_for_doctor_not_actor_or_colleagues(self):
        case = self.new_case()
        row = self.only(Kind.NEW_CASE)
        self.assertEqual(row.recipient, self.doctor)
        self.assertEqual(row.case, case)
        self.assertEqual(row.state, State.PENDING)
        self.assertEqual(self.rows().count(), 1)

    def test_accept_decline_and_cancel_queue_for_the_other_side(self):
        case = self.new_case()
        perform_action(self.doctor.pk, case.pk, "accept")
        accepted = self.only(Kind.CASE_ACCEPTED)
        self.assertEqual(accepted.recipient, self.staff)

        declined_case = self.new_case()
        perform_action(self.doctor.pk, declined_case.pk, "decline")
        self.assertEqual(self.only(Kind.CASE_DECLINED).recipient, self.staff)

        cancelled_case = self.new_case()
        perform_action(self.staff.pk, cancelled_case.pk, "cancel")
        self.assertEqual(self.only(Kind.CASE_CANCELLED).recipient, self.doctor)

    def test_response_and_each_correction_queue_for_creator(self):
        case = self.new_case()
        self.respond(case)
        self.assertEqual(self.only(Kind.RESPONSE_READY).recipient, self.staff)
        for _ in range(2):
            add_correction(
                self.doctor.pk,
                case.pk,
                {
                    "reason": "Fictional reason.",
                    "correction": "Fictional correction.",
                    "attestation": True,
                    "current_password": self.password,
                },
            )
            perform_action(self.staff.pk, case.pk, "acknowledge")
        corrections = self.rows(Kind.CORRECTION_ADDED)
        self.assertEqual(corrections.count(), 2)
        self.assertTrue(all(row.recipient == self.staff for row in corrections))

    def test_consent_withdrawal_queues_for_doctor(self):
        case = self.new_case()
        withdraw_consent(
            self.staff.pk,
            case.pk,
            {"method": "VERBAL", "party": "PATIENT", "note": "", "confirmed": True},
        )
        self.assertEqual(self.only(Kind.CONSENT_WITHDRAWN).recipient, self.doctor)

    def test_video_request_and_consent_queue_for_the_other_side(self):
        case = self.new_case()
        perform_action(self.doctor.pk, case.pk, "accept")
        perform_action(self.doctor.pk, case.pk, "request-video")
        self.assertEqual(self.only(Kind.VIDEO_REQUESTED).recipient, self.staff)
        perform_action(self.staff.pk, case.pk, "video-consent", video_consent=True)
        self.assertEqual(self.only(Kind.VIDEO_CONSENT).recipient, self.doctor)

    def test_dedupe_prevents_duplicate_queueing(self):
        case = self.new_case()
        again = queue_notification(Kind.NEW_CASE, case, self.doctor.pk, self.staff.pk)
        self.assertEqual(again.pk, self.only(Kind.NEW_CASE).pk)
        self.assertEqual(self.rows().count(), 1)

    def test_actor_is_never_notified_and_preference_off_queues_nothing(self):
        case = self.new_case()
        self.assertIsNone(
            queue_notification(Kind.CASE_ACCEPTED, case, self.staff.pk, self.staff.pk)
        )
        self.doctor.email_notifications_enabled = False
        self.doctor.save(update_fields=["email_notifications_enabled"])
        self.new_case()
        self.assertEqual(self.rows(Kind.NEW_CASE).count(), 1)  # only the first case

    @override_settings(NOTIFICATIONS_ENABLED=False)
    def test_kill_switch_queues_and_sends_nothing(self):
        self.new_case()
        self.assertEqual(self.rows().count(), 0)
        self.assertEqual(send_pending()["checked"], 0)

    def test_rolled_back_event_queues_nothing(self):
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                self.new_case()
                raise RuntimeError("rollback")
        self.assertEqual(Case.objects.count(), 0)
        self.assertEqual(self.rows().count(), 0)


class SendingTests(NotificationFixture):
    def test_worker_sends_privacy_safe_email_and_marks_sent(self):
        case = self.new_case()
        counts = send_pending()
        self.assertEqual(counts["sent"], 1)
        row = self.only(Kind.NEW_CASE)
        self.assertEqual(row.state, State.SENT)
        self.assertIsNotNone(row.sent_at)
        self.assertEqual(row.attempts, 1)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [self.doctor.email])
        for secret in ("Fictional Adult", "SYNTHETIC-42", "secret complaint"):
            self.assertNotIn(secret, message.subject)
            self.assertNotIn(secret, message.body)
        self.assertIn(str(case.pk), message.body)
        self.assertIn("no patient details", message.body)
        # A second drain does not resend.
        self.assertEqual(send_pending()["checked"], 0)
        self.assertEqual(len(mail.outbox), 1)

    def test_withdrawal_and_cancellation_notices_link_to_inbox_and_still_send(self):
        withdrawn = self.new_case()
        withdraw_consent(
            self.staff.pk,
            withdrawn.pk,
            {"method": "VERBAL", "party": "PATIENT", "note": "", "confirmed": True},
        )
        cancelled = self.new_case()
        perform_action(self.staff.pk, cancelled.pk, "cancel")
        # Even with the locum link revoked afterwards, generic notices send.
        LocumLink.objects.filter(doctor=self.doctor).update(state=LocumLink.State.REVOKED)
        counts = send_pending()
        self.assertEqual(self.only(Kind.CONSENT_WITHDRAWN).state, State.SENT)
        self.assertEqual(self.only(Kind.CASE_CANCELLED).state, State.SENT)
        # The stale new-case notices for both cases are skipped instead.
        self.assertTrue(all(row.state == State.SKIPPED for row in self.rows(Kind.NEW_CASE)))
        self.assertEqual(counts["sent"], 2)
        for message in mail.outbox:
            self.assertNotIn(str(withdrawn.pk), message.body)
            self.assertNotIn(str(cancelled.pk), message.body)

    def test_skipped_when_recipient_disabled_deactivated_or_unverified(self):
        self.new_case()
        self.doctor.email_notifications_enabled = False
        self.doctor.save(update_fields=["email_notifications_enabled"])
        self.assertEqual(send_pending()["skipped"], 1)
        self.assertEqual(len(mail.outbox), 0)

        self.doctor.email_notifications_enabled = True
        self.doctor.is_active = False
        self.doctor.save(update_fields=["email_notifications_enabled", "is_active"])
        case = Case.objects.get()
        queue_notification(Kind.VIDEO_CONSENT, case, self.doctor.pk, self.staff.pk)
        # Queue-time check already refuses inactive recipients.
        self.assertEqual(self.rows(Kind.VIDEO_CONSENT).count(), 0)

    def test_skipped_when_link_revoked_or_licence_expired(self):
        self.new_case()
        LocumLink.objects.filter(doctor=self.doctor).update(state=LocumLink.State.REVOKED)
        self.assertEqual(send_pending()["skipped"], 1)
        self.assertEqual(len(mail.outbox), 0)

    def test_skipped_when_licence_expired_before_send(self):
        self.new_case()
        self.doctor.doctor_verification_expires_at = timezone.now() - timedelta(days=1)
        self.doctor.save(update_fields=["doctor_verification_expires_at"])
        self.assertEqual(send_pending()["skipped"], 1)

    def test_staff_notice_skipped_when_creator_left_hospital(self):
        case = self.new_case()
        perform_action(self.doctor.pk, case.pk, "accept")
        other = Hospital.objects.create(name="Fictional Elm", is_approved=True)
        self.staff.hospital = other
        self.staff.save(update_fields=["hospital"])
        send_pending()
        self.assertEqual(self.only(Kind.CASE_ACCEPTED).state, State.SKIPPED)

    def test_smtp_failure_retries_with_backoff_then_gives_up(self):
        self.new_case()
        with patch("care.notifications.send_mail", side_effect=OSError("smtp down for doctor")):
            counts = send_pending()
            self.assertEqual(counts["retry"], 1)
            row = self.only(Kind.NEW_CASE)
            self.assertEqual(row.state, State.PENDING)
            self.assertEqual(row.attempts, 1)
            self.assertEqual(row.last_error, "OSError")  # class only, no message
            self.assertGreater(row.next_attempt_at, timezone.now())
            # Not due yet: a second drain does nothing.
            self.assertEqual(send_pending()["checked"], 0)
            for _ in range(MAX_ATTEMPTS - 1):
                NotificationOutbox.objects.filter(pk=row.pk).update(
                    next_attempt_at=timezone.now() - timedelta(seconds=1)
                )
                send_pending()
            row.refresh_from_db()
            self.assertEqual(row.state, State.FAILED)
            self.assertEqual(row.attempts, MAX_ATTEMPTS)

    def test_process_tasks_command_drains_notifications(self):
        self.new_case()
        out = StringIO()
        call_command("process_tasks", stdout=out)
        self.assertIn("notifications:", out.getvalue())
        self.assertEqual(self.only(Kind.NEW_CASE).state, State.SENT)
        self.assertEqual(len(mail.outbox), 1)


class PreferenceTests(NotificationFixture):
    def test_toggle_requires_auth_and_persists(self):
        url = reverse("accounts:notification-preference")
        self.assertEqual(self.client.post(url, {}).status_code, 302)
        self.client.force_login(self.doctor)
        response = self.client.post(url, {})
        self.assertRedirects(response, reverse("accounts:security"))
        self.doctor.refresh_from_db()
        self.assertFalse(self.doctor.email_notifications_enabled)
        self.client.post(url, {"email_notifications_enabled": "on"})
        self.doctor.refresh_from_db()
        self.assertTrue(self.doctor.email_notifications_enabled)

    def test_security_page_shows_toggle(self):
        self.client.force_login(self.doctor)
        response = self.client.get(reverse("accounts:security"))
        self.assertContains(response, "Case notifications")
        self.assertContains(response, "never contain patient details")
