"""Doctor-invitation and hospital-transfer emails; fictional records only."""

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import Hospital, LocumLink, User
from accounts.services import (
    change_link,
    decide_hospital_transfer,
    invite_doctor,
    request_hospital_transfer,
)

from .models import NotificationOutbox
from .notifications import send_pending

Kind = NotificationOutbox.Kind
State = NotificationOutbox.State


class AccountNotificationFixture(TestCase):
    password = "Fictional-Password-42!"

    def setUp(self):
        mail.outbox = []
        self.hospital = Hospital.objects.create(name="Fictional Cedar", is_approved=True)
        self.other_hospital = Hospital.objects.create(name="Fictional Palm", is_approved=True)
        self.staff = self.make_user("cedar@example.test", User.Role.STAFF, self.hospital)
        self.palm_staff = self.make_user("palm@example.test", User.Role.STAFF, self.other_hospital)
        self.doctor = User.objects.create_user(
            email="doctor@example.test",
            password=self.password,
            role=User.Role.DOCTOR,
            email_verified_at=timezone.now(),
            doctor_verified=True,
        )
        self.nurse = self.make_user("nurse@example.test", User.Role.NURSE, self.hospital)

    def make_user(self, email, role, hospital):
        return User.objects.create_user(
            email=email,
            password=self.password,
            first_name="Fictional Person",
            role=role,
            hospital=hospital,
            email_verified_at=timezone.now(),
            nurse_verified=True,
        )

    def rows(self, kind):
        return NotificationOutbox.objects.filter(kind=kind)


class DoctorInvitationEmailTests(AccountNotificationFixture):
    def test_invite_queues_and_worker_sends_hospital_name_no_patient_data(self):
        invite_doctor(self.staff.pk, self.doctor.email)
        row = self.rows(Kind.DOCTOR_INVITED).get()
        self.assertEqual(row.recipient, self.doctor)
        self.assertIsNone(row.case)
        counts = send_pending()
        self.assertEqual(counts["sent"], 1)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [self.doctor.email])
        self.assertIn("Fictional Cedar", message.subject)
        self.assertIn("Fictional Cedar", message.body)
        self.assertIn("Hospitals", message.body)
        self.assertIn("/accounts/links/", message.body)
        for forbidden in ("patient", "complaint", "diagnosis", "vitals"):
            self.assertNotIn(forbidden, message.body.lower())

    def test_reinvite_after_decline_sends_again(self):
        link = invite_doctor(self.staff.pk, self.doctor.email)
        send_pending()
        change_link(self.doctor.pk, link.pk, "decline")
        invite_doctor(self.staff.pk, self.doctor.email)
        self.assertEqual(self.rows(Kind.DOCTOR_INVITED).count(), 2)
        counts = send_pending()
        self.assertEqual(counts["sent"], 1)
        self.assertEqual(len(mail.outbox), 2)

    def test_unsent_invite_superseded_by_reinvite_sends_once(self):
        link = invite_doctor(self.staff.pk, self.doctor.email)
        change_link(self.doctor.pk, link.pk, "decline")
        invite_doctor(self.staff.pk, self.doctor.email)
        counts = send_pending()
        self.assertEqual(counts["sent"], 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(self.rows(Kind.DOCTOR_INVITED).filter(state=State.SKIPPED).count(), 1)

    def test_opt_out_respected(self):
        self.doctor.email_notifications_enabled = False
        self.doctor.save(update_fields=["email_notifications_enabled"])
        invite_doctor(self.staff.pk, self.doctor.email)
        self.assertEqual(self.rows(Kind.DOCTOR_INVITED).count(), 0)
        send_pending()
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(NOTIFICATIONS_ENABLED=False)
    def test_kill_switch_queues_and_sends_nothing(self):
        invite_doctor(self.staff.pk, self.doctor.email)
        self.assertEqual(self.rows(Kind.DOCTOR_INVITED).count(), 0)
        self.assertEqual(send_pending()["checked"], 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_accepted_before_send_is_skipped(self):
        link = invite_doctor(self.staff.pk, self.doctor.email)
        change_link(self.doctor.pk, link.pk, "accept")
        counts = send_pending()
        self.assertEqual(counts["skipped"], 1)
        self.assertEqual(len(mail.outbox), 0)

    def test_declined_before_send_is_skipped(self):
        link = invite_doctor(self.staff.pk, self.doctor.email)
        change_link(self.doctor.pk, link.pk, "decline")
        counts = send_pending()
        self.assertEqual(counts["skipped"], 1)
        self.assertEqual(len(mail.outbox), 0)

    def test_opt_out_after_queueing_is_skipped_at_send(self):
        invite_doctor(self.staff.pk, self.doctor.email)
        self.doctor.email_notifications_enabled = False
        self.doctor.save(update_fields=["email_notifications_enabled"])
        counts = send_pending()
        self.assertEqual(counts["skipped"], 1)
        self.assertEqual(len(mail.outbox), 0)

    def test_doctor_no_longer_eligible_at_send_is_skipped(self):
        invite_doctor(self.staff.pk, self.doctor.email)
        self.doctor.doctor_verified = False
        self.doctor.save(update_fields=["doctor_verified"])
        counts = send_pending()
        self.assertEqual(counts["skipped"], 1)
        self.assertEqual(len(mail.outbox), 0)
        link = LocumLink.objects.get()
        self.assertEqual(link.state, LocumLink.State.PENDING)


class TransferEmailTests(AccountNotificationFixture):
    def test_request_notifies_destination_staff_and_decision_notifies_mover(self):
        transfer = request_hospital_transfer(self.nurse.pk, self.other_hospital.pk)
        row = self.rows(Kind.TRANSFER_REQUESTED).get()
        self.assertEqual(row.recipient, self.palm_staff)
        counts = send_pending()
        self.assertEqual(counts["sent"], 1)
        self.assertIn("Fictional Palm", mail.outbox[0].subject)
        self.assertIn("Care team", mail.outbox[0].body)

        decide_hospital_transfer(self.palm_staff.pk, transfer.pk, approve=True)
        decision = self.rows(Kind.TRANSFER_APPROVED).get()
        self.assertEqual(decision.recipient, self.nurse)
        counts = send_pending()
        self.assertEqual(counts["sent"], 1)
        self.assertIn("Fictional Palm", mail.outbox[1].subject)
        self.assertEqual(mail.outbox[1].to, [self.nurse.email])

    def test_rejection_notifies_mover_and_stale_request_email_skipped(self):
        transfer = request_hospital_transfer(self.nurse.pk, self.other_hospital.pk)
        decide_hospital_transfer(self.palm_staff.pk, transfer.pk, approve=False)
        counts = send_pending()
        # Request email is stale (already decided); rejection email sends.
        self.assertEqual(counts["skipped"], 1)
        self.assertEqual(counts["sent"], 1)
        self.assertEqual(mail.outbox[0].to, [self.nurse.email])
        self.assertIn("not approved", mail.outbox[0].subject)

    def test_transfer_opt_out_respected(self):
        self.palm_staff.email_notifications_enabled = False
        self.palm_staff.save(update_fields=["email_notifications_enabled"])
        request_hospital_transfer(self.nurse.pk, self.other_hospital.pk)
        self.assertEqual(self.rows(Kind.TRANSFER_REQUESTED).count(), 0)
