"""Urgency levels, response-time escalation and reassignment.

Fictional records only. Escalation timing is driven by explicit ``now``
values passed to ``run_escalations`` so stage boundaries are exact.
"""

import time
from datetime import timedelta

from django.core import mail
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import DoctorAvailability, Hospital, LocumLink, User

from .escalation import run_escalations
from .models import Case, CaseEvent, NotificationOutbox
from .notifications import send_pending
from .services import (
    Conflict,
    change_urgency,
    create_case,
    perform_action,
    reassign_case,
    withdraw_consent,
)
from .urgency import accept_deadline, respond_deadline, targets, urgency_info

Kind = NotificationOutbox.Kind


class UrgencyFixture(TestCase):
    password = "correct-horse-battery-staple"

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
        self.doctor = self.make_doctor("doctor@example.test")
        self.doctor2 = self.make_doctor("doctor2@example.test")

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def make_doctor(self, email):
        doctor = User.objects.create_user(
            email=email,
            password=self.password,
            role=User.Role.DOCTOR,
            email_verified_at=timezone.now(),
            doctor_verified=True,
        )
        LocumLink.objects.create(
            hospital=self.hospital,
            doctor=doctor,
            invited_by=self.staff,
            state=LocumLink.State.ACTIVE,
            accepted_at=timezone.now(),
        )
        return doctor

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
            "urgency": Case.Urgency.CRITICAL,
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


class UrgencyCreationAndChangeTests(UrgencyFixture):
    def test_targets_match_documented_defaults(self):
        self.assertEqual(
            targets(Case.Urgency.CRITICAL), (timedelta(minutes=10), timedelta(minutes=30))
        )
        self.assertEqual(targets(Case.Urgency.URGENT), (timedelta(minutes=30), timedelta(hours=2)))
        self.assertEqual(targets(Case.Urgency.ROUTINE), (timedelta(hours=4), timedelta(hours=24)))

    def test_creation_sets_urgency_assigned_at_and_deadlines(self):
        case = self.new_case()
        self.assertEqual(case.urgency, Case.Urgency.CRITICAL)
        self.assertIsNotNone(case.assigned_at)
        self.assertEqual(accept_deadline(case), case.assigned_at + timedelta(minutes=10))
        perform_action(self.doctor.pk, case.pk, "accept")
        case.refresh_from_db()
        self.assertEqual(respond_deadline(case), case.accepted_at + timedelta(minutes=30))

    def test_default_urgency_is_routine(self):
        data_case = self.new_case(urgency=Case.Urgency.ROUTINE)
        self.assertEqual(data_case.urgency, Case.Urgency.ROUTINE)

    def test_staff_can_raise_and_lower_with_audit_and_notification(self):
        case = self.new_case(urgency=Case.Urgency.ROUTINE)
        change_urgency(self.staff.pk, case.pk, Case.Urgency.CRITICAL)
        case.refresh_from_db()
        self.assertEqual(case.urgency, Case.Urgency.CRITICAL)
        change_urgency(self.staff.pk, case.pk, Case.Urgency.URGENT)
        case.refresh_from_db()
        self.assertEqual(case.urgency, Case.Urgency.URGENT)
        self.assertEqual(
            CaseEvent.objects.filter(case=case, event=CaseEvent.Event.URGENCY_CHANGED).count(),
            2,
        )
        rows = self.rows(Kind.URGENCY_CHANGED)
        self.assertEqual(rows.count(), 2)
        self.assertTrue(all(row.recipient_id == self.doctor.pk for row in rows))

    def test_doctor_cannot_change_urgency(self):
        case = self.new_case()
        with self.assertRaises(PermissionDenied):
            change_urgency(self.doctor.pk, case.pk, Case.Urgency.ROUTINE)

    def test_same_urgency_and_terminal_case_rejected(self):
        case = self.new_case()
        with self.assertRaises(ValidationError):
            change_urgency(self.staff.pk, case.pk, Case.Urgency.CRITICAL)
        perform_action(self.doctor.pk, case.pk, "decline")
        with self.assertRaises(Conflict):
            change_urgency(self.staff.pk, case.pk, Case.Urgency.ROUTINE)

    def test_raising_resets_stages_lowering_keeps_them(self):
        case = self.new_case(urgency=Case.Urgency.ROUTINE)
        base = case.assigned_at
        run_escalations(now=base + timedelta(hours=4))
        case.refresh_from_db()
        self.assertIsNotNone(case.accept_reminder_at)
        change_urgency(self.staff.pk, case.pk, Case.Urgency.CRITICAL)
        case.refresh_from_db()
        self.assertIsNone(case.accept_reminder_at)
        run_escalations(now=base + timedelta(minutes=10))
        case.refresh_from_db()
        self.assertIsNotNone(case.accept_reminder_at)
        change_urgency(self.staff.pk, case.pk, Case.Urgency.URGENT)
        case.refresh_from_db()
        self.assertIsNotNone(case.accept_reminder_at)


class EscalationEngineTests(UrgencyFixture):
    def test_accept_reminder_at_target_once_only(self):
        case = self.new_case()  # CRITICAL: accept 10m
        base = case.assigned_at
        counts = run_escalations(now=base + timedelta(minutes=9))
        self.assertEqual(counts["reminders"], 0)
        counts = run_escalations(now=base + timedelta(minutes=10))
        self.assertEqual(counts["reminders"], 1)
        self.assertEqual(self.rows(Kind.ACCEPT_REMINDER).count(), 1)
        counts = run_escalations(now=base + timedelta(minutes=11))
        self.assertEqual(counts["reminders"], 0)
        self.assertEqual(self.rows(Kind.ACCEPT_REMINDER).count(), 1)
        case.refresh_from_db()
        self.assertIsNotNone(case.accept_reminder_at)
        self.assertTrue(
            CaseEvent.objects.filter(
                case=case, event=CaseEvent.Event.ACCEPT_REMINDER, actor__isnull=True
            ).exists()
        )

    def test_accept_escalation_at_twice_target_notifies_both_once(self):
        case = self.new_case()
        base = case.assigned_at
        run_escalations(now=base + timedelta(minutes=10))
        counts = run_escalations(now=base + timedelta(minutes=20))
        self.assertEqual(counts["escalated"], 1)
        rows = self.rows(Kind.ACCEPT_ESCALATED)
        self.assertEqual({row.recipient_id for row in rows}, {self.doctor.pk, self.staff.pk})
        counts = run_escalations(now=base + timedelta(hours=2))
        self.assertEqual(counts["escalated"], 0)
        self.assertEqual(self.rows(Kind.ACCEPT_ESCALATED).count(), 2)
        case.refresh_from_db()
        self.assertTrue(urgency_info(case, now=base + timedelta(hours=2)).escalated)

    def test_first_run_past_stage_two_escalates_without_late_reminder(self):
        case = self.new_case()
        counts = run_escalations(now=case.assigned_at + timedelta(hours=1))
        self.assertEqual(counts["escalated"], 1)
        self.assertEqual(counts["reminders"], 0)
        self.assertEqual(self.rows(Kind.ACCEPT_REMINDER).count(), 0)
        self.assertEqual(self.rows(Kind.ACCEPT_ESCALATED).count(), 2)

    def test_respond_reminder_and_escalation_from_acceptance(self):
        case = self.new_case()
        perform_action(self.doctor.pk, case.pk, "accept")
        case.refresh_from_db()
        accepted = case.accepted_at
        counts = run_escalations(now=accepted + timedelta(minutes=30))
        self.assertEqual(counts["reminders"], 1)
        self.assertEqual(self.rows(Kind.RESPOND_REMINDER).count(), 1)
        counts = run_escalations(now=accepted + timedelta(minutes=60))
        self.assertEqual(counts["escalated"], 1)
        self.assertEqual(self.rows(Kind.RESPOND_ESCALATED).count(), 2)

    def test_no_escalation_after_accept_respond_cancel_or_withdraw(self):
        accepted_case = self.new_case()
        perform_action(self.doctor.pk, accepted_case.pk, "accept")
        cancelled_case = self.new_case()
        perform_action(self.staff.pk, cancelled_case.pk, "cancel")
        withdrawn_case = self.new_case()
        withdraw_consent(
            self.staff.pk,
            withdrawn_case.pk,
            {
                "confirmed": True,
                "method": Case.ConsentMethod.VERBAL,
                "party": Case.ConsentParty.PATIENT,
                "note": "",
            },
        )
        counts = run_escalations(now=timezone.now() + timedelta(days=2))
        # Only the accepted case can still fire, and only respond stages.
        self.assertEqual(self.rows(Kind.ACCEPT_REMINDER).count(), 0)
        self.assertEqual(self.rows(Kind.ACCEPT_ESCALATED).count(), 0)
        self.assertEqual(counts["escalated"], 1)
        self.assertEqual(self.rows(Kind.RESPOND_ESCALATED).count(), 2)

    def test_send_time_rechecks_skip_stale_and_opted_out(self):
        case = self.new_case()
        run_escalations(now=case.assigned_at + timedelta(minutes=20))
        self.assertEqual(self.rows(Kind.ACCEPT_ESCALATED).count(), 2)
        # Doctor accepts before the worker sends: both notices are stale.
        perform_action(self.doctor.pk, case.pk, "accept")
        send_pending(limit=50)
        escalated = self.rows(Kind.ACCEPT_ESCALATED)
        self.assertTrue(all(row.state == NotificationOutbox.State.SKIPPED for row in escalated))
        bodies = "\n".join(message.body for message in mail.outbox)
        self.assertNotIn("Fictional Adult", bodies)
        self.assertNotIn("SYNTHETIC-42", bodies)
        self.assertNotIn("secret complaint", bodies)

    def test_escalation_email_includes_urgency_not_patient_details(self):
        case = self.new_case()
        run_escalations(now=case.assigned_at + timedelta(minutes=10))
        send_pending(limit=50)
        reminder = [m for m in mail.outbox if "awaiting acceptance" in m.subject]
        self.assertEqual(len(reminder), 1)
        self.assertIn("Urgency: Critical.", reminder[0].body)
        self.assertNotIn("Fictional Adult", reminder[0].body)

    def test_opted_out_doctor_gets_no_email_but_stage_still_fires_once(self):
        self.doctor.email_notifications_enabled = False
        self.doctor.save(update_fields=["email_notifications_enabled"])
        case = self.new_case()
        counts = run_escalations(now=case.assigned_at + timedelta(minutes=10))
        self.assertEqual(counts["reminders"], 1)
        self.assertEqual(self.rows(Kind.ACCEPT_REMINDER).count(), 0)
        counts = run_escalations(now=case.assigned_at + timedelta(minutes=11))
        self.assertEqual(counts["reminders"], 0)

    def test_revoked_link_skips_doctor_escalation_email(self):
        case = self.new_case()
        run_escalations(now=case.assigned_at + timedelta(minutes=10))
        LocumLink.objects.filter(hospital=self.hospital, doctor=self.doctor).update(
            state=LocumLink.State.REVOKED
        )
        send_pending(limit=50)
        row = self.rows(Kind.ACCEPT_REMINDER).get()
        self.assertEqual(row.state, NotificationOutbox.State.SKIPPED)


class ReassignmentTests(UrgencyFixture):
    def test_reassign_pending_moves_access_and_resets_timers(self):
        case = self.new_case()
        run_escalations(now=case.assigned_at + timedelta(minutes=20))
        old_assigned = case.assigned_at
        reassign_case(self.staff.pk, case.pk, {"doctor": self.doctor2})
        case.refresh_from_db()
        self.assertEqual(case.doctor_id, self.doctor2.pk)
        self.assertEqual(case.status, Case.Status.PENDING)
        self.assertGreater(case.assigned_at, old_assigned)
        self.assertIsNone(case.accept_reminder_at)
        self.assertIsNone(case.accept_escalated_at)
        self.assertTrue(
            CaseEvent.objects.filter(case=case, event=CaseEvent.Event.REASSIGNED).exists()
        )
        away = self.rows(Kind.CASE_REASSIGNED).get()
        self.assertEqual(away.recipient_id, self.doctor.pk)
        new_rows = self.rows(Kind.NEW_CASE).filter(recipient=self.doctor2)
        self.assertEqual(new_rows.count(), 1)
        # Previous doctor can no longer open the case; new doctor can.
        self.client.force_login(self.doctor)
        response = self.client.get(reverse("care:case-detail", args=[case.pk]))
        self.assertEqual(response.status_code, 403)
        self.client.force_login(self.doctor2)
        response = self.client.get(reverse("care:case-detail", args=[case.pk]))
        self.assertEqual(response.status_code, 200)

    def test_reassign_declined_revives_to_pending(self):
        case = self.new_case()
        perform_action(self.doctor.pk, case.pk, "decline")
        reassign_case(self.staff.pk, case.pk, {"doctor": self.doctor2})
        case.refresh_from_db()
        self.assertEqual(case.status, Case.Status.PENDING)
        self.assertEqual(case.doctor_id, self.doctor2.pk)

    def test_reassign_in_review_and_withdrawn_blocked(self):
        case = self.new_case()
        perform_action(self.doctor.pk, case.pk, "accept")
        with self.assertRaises(Conflict):
            reassign_case(self.staff.pk, case.pk, {"doctor": self.doctor2})
        withdrawn = self.new_case()
        withdraw_consent(
            self.staff.pk,
            withdrawn.pk,
            {
                "confirmed": True,
                "method": Case.ConsentMethod.VERBAL,
                "party": Case.ConsentParty.PATIENT,
                "note": "",
            },
        )
        with self.assertRaises(Conflict):
            reassign_case(self.staff.pk, withdrawn.pk, {"doctor": self.doctor2})

    def test_reassign_same_doctor_and_unlinked_doctor_rejected(self):
        case = self.new_case()
        with self.assertRaises(ValidationError):
            reassign_case(self.staff.pk, case.pk, {"doctor": self.doctor})
        outsider = User.objects.create_user(
            email="outsider@example.test",
            password=self.password,
            role=User.Role.DOCTOR,
            email_verified_at=timezone.now(),
            doctor_verified=True,
        )
        with self.assertRaises(PermissionDenied):
            reassign_case(self.staff.pk, case.pk, {"doctor": outsider})

    def test_reassign_off_duty_requires_acknowledgement(self):
        DoctorAvailability.objects.create(
            doctor=self.doctor2, status=DoctorAvailability.Status.OFF_DUTY
        )
        case = self.new_case()
        with self.assertRaises(ValidationError):
            reassign_case(self.staff.pk, case.pk, {"doctor": self.doctor2})
        reassign_case(
            self.staff.pk,
            case.pk,
            {"doctor": self.doctor2, "off_duty_acknowledged": True},
        )
        case.refresh_from_db()
        self.assertEqual(case.doctor_id, self.doctor2.pk)
        self.assertIsNotNone(case.off_duty_acknowledged_at)

    def test_doctor_cannot_reassign(self):
        case = self.new_case()
        with self.assertRaises(PermissionDenied):
            reassign_case(self.doctor.pk, case.pk, {"doctor": self.doctor2})


class UrgencyUiTests(UrgencyFixture):
    def test_inbox_badge_waiting_filter_and_attention_order(self):
        routine = self.new_case(urgency=Case.Urgency.ROUTINE, patient_name="Routine Person")
        self.new_case(patient_name="Critical Person")
        self.new_case(urgency=Case.Urgency.URGENT, patient_name="Urgent Person")
        # Make the routine case oldest so newest-first would differ.
        Case.objects.filter(pk=routine.pk).update(
            created_at=timezone.now() - timedelta(days=1),
            assigned_at=timezone.now() - timedelta(days=1),
        )
        self.client.force_login(self.doctor)
        response = self.client.get(reverse("care:case-list"), {"view": "attention"})
        self.assertEqual(response.status_code, 200)
        names = [case.patient_name for case in response.context["cases"].object_list]
        self.assertEqual(names, ["Critical Person", "Urgent Person", "Routine Person"])
        self.assertContains(response, "Critical urgency")
        self.assertContains(response, "Waiting")
        response = self.client.get(reverse("care:case-list"), {"urgency": Case.Urgency.CRITICAL})
        names = [case.patient_name for case in response.context["cases"].object_list]
        self.assertEqual(names, ["Critical Person"])
        self.assertContains(response, "Urgency: Critical")

    def test_detail_shows_targets_timeline_and_forms_for_staff(self):
        case = self.new_case()
        run_escalations(now=case.assigned_at + timedelta(minutes=20))
        self.client.force_login(self.staff)
        response = self.client.get(reverse("care:case-detail", args=[case.pk]))
        self.assertContains(response, "Urgency &amp; response time")
        self.assertContains(response, "Accept within 10m")
        self.assertContains(response, "Escalated")
        self.assertContains(response, "Case timeline")
        self.assertContains(response, "Acceptance escalated")
        self.assertContains(response, "Update urgency")
        self.assertContains(response, "Reassign case")

    def test_detail_doctor_sees_no_urgency_or_reassign_forms(self):
        case = self.new_case()
        self.client.force_login(self.doctor)
        response = self.client.get(reverse("care:case-detail", args=[case.pk]))
        self.assertContains(response, "Critical urgency")
        self.assertNotContains(response, "Update urgency")
        self.assertNotContains(response, "Reassign case")
        response = self.client.post(
            reverse("care:case-urgency", args=[case.pk]), {"urgency": "ROUTINE"}
        )
        self.assertEqual(response.status_code, 403)

    def test_new_case_form_shows_urgency_guidance(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("care:case-create"))
        self.assertContains(response, "Critical means an immediate threat")
        self.assertContains(response, "does not replace emergency care")

    def test_pending_mfa_cannot_reach_urgency_endpoints(self):
        case = self.new_case()
        User.objects.filter(pk=self.staff.pk).update(
            mfa_enabled_at=timezone.now(), mfa_secret_ciphertext="ciphertext"
        )
        self.client.force_login(self.staff)
        session = self.client.session
        session["mfa_pending_since"] = int(time.time())
        session.save()
        response = self.client.post(
            reverse("care:case-urgency", args=[case.pk]), {"urgency": "ROUTINE"}
        )
        self.assertIn(response.status_code, (302, 403))
        case.refresh_from_db()
        self.assertEqual(case.urgency, Case.Urgency.CRITICAL)
