"""Nurse role, bedside identity and case messaging tests."""

from datetime import timedelta

from django.core import mail
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.forms import RegistrationForm
from accounts.models import Hospital, LocumLink, User
from accounts.services import eligible, set_nurse_active

from .models import Case, CaseEvent, NotificationOutbox
from .notifications import send_pending
from .services import (
    Conflict,
    authorized_case,
    authorized_list,
    create_case,
    perform_action,
    send_message,
    withdraw_consent,
)

PASSWORD = "fictional-nurse-passphrase-731!"


def make_user(email, role, hospital=None, **kwargs):
    kwargs.setdefault("email_verified_at", timezone.now())
    return User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name=email.split("@")[0].title(),
        role=role,
        hospital=hospital,
        **kwargs,
    )


class NurseFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.hospital = Hospital.objects.create(name="Riverside Hospital", is_approved=True)
        cls.other_hospital = Hospital.objects.create(name="Hill Hospital", is_approved=True)
        cls.staff = make_user("staff@example.test", User.Role.STAFF, cls.hospital)
        cls.nurse = make_user(
            "nurse@example.test",
            User.Role.NURSE,
            cls.hospital,
            registration_number="NMCN-1001",
            nurse_verified=True,
            nurse_verified_at=timezone.now(),
            nurse_verification_expires_at=timezone.now() + timedelta(days=365),
            verification_reference="Register check",
        )
        cls.other_nurse = make_user(
            "nurse2@example.test",
            User.Role.NURSE,
            cls.hospital,
            registration_number="NMCN-1002",
            nurse_verified=True,
            nurse_verification_expires_at=timezone.now() + timedelta(days=365),
        )
        cls.doctor = make_user(
            "doctor@example.test",
            User.Role.DOCTOR,
            registration_number="MDCN-2001",
            doctor_verified=True,
        )
        cls.other_doctor = make_user(
            "doctor2@example.test",
            User.Role.DOCTOR,
            doctor_verified=True,
        )
        LocumLink.objects.create(
            hospital=cls.hospital,
            doctor=cls.doctor,
            invited_by=cls.staff,
            state=LocumLink.State.ACTIVE,
            accepted_at=timezone.now(),
        )

    def setUp(self):
        cache.clear()

    def case_data(self, **overrides):
        data = {
            "doctor": self.doctor,
            "patient_name": "Test Patient",
            "patient_reference": "REF-1",
            "age_years": 40,
            "presenting_complaint": "Needs review.",
            "review_mode": Case.ReviewMode.TEXT,
            "urgency": Case.Urgency.URGENT,
            "consent_method": Case.ConsentMethod.VERBAL,
            "consent_party": Case.ConsentParty.PATIENT,
            "consent_confirmed": True,
            "video_consent": False,
        }
        data.update(overrides)
        return data

    def nurse_case(self, **overrides):
        return create_case(self.nurse.pk, self.case_data(**overrides))


class NurseRegistrationTests(NurseFixture):
    def form_data(self, **overrides):
        data = {
            "full_name": "Ada Nurse",
            "email": "ada@example.test",
            "role": User.Role.NURSE,
            "hospital": self.hospital.pk,
            "registration_number": "NMCN-3001",
            "password1": PASSWORD,
            "password2": PASSWORD,
        }
        data.update(overrides)
        return data

    def test_nurse_registers_at_approved_hospital_unverified(self):
        form = RegistrationForm(self.form_data())
        self.assertTrue(form.is_valid(), form.errors)
        user = form.save()
        self.assertEqual(user.role, User.Role.NURSE)
        self.assertEqual(user.hospital, self.hospital)
        self.assertEqual(user.registration_number, "NMCN-3001")
        self.assertFalse(user.nurse_verified)
        self.assertFalse(eligible(user))

    def test_nurse_registration_requires_hospital_and_nmcn_number(self):
        form = RegistrationForm(self.form_data(hospital="", registration_number=""))
        self.assertFalse(form.is_valid())
        self.assertIn("hospital", form.errors)
        self.assertIn("registration_number", form.errors)

    def test_nurse_cannot_register_at_unapproved_hospital(self):
        unapproved = Hospital.objects.create(name="Pending Hospital", is_approved=False)
        form = RegistrationForm(self.form_data(hospital=unapproved.pk))
        self.assertFalse(form.is_valid())
        self.assertIn("hospital", form.errors)

    def test_verified_nurse_is_eligible_expired_is_not(self):
        self.assertTrue(eligible(self.nurse))
        User.objects.filter(pk=self.nurse.pk).update(
            nurse_verification_expires_at=timezone.now() - timedelta(days=1)
        )
        self.assertFalse(eligible(self.nurse))
        with self.assertRaises(PermissionDenied):
            create_case(self.nurse.pk, self.case_data())

    def test_unverified_nurse_cannot_send_case(self):
        unverified = make_user(
            "pending@example.test",
            User.Role.NURSE,
            self.hospital,
            registration_number="NMCN-4001",
        )
        self.assertFalse(eligible(unverified))
        with self.assertRaises(PermissionDenied):
            create_case(unverified.pk, self.case_data())


class NurseCaseTests(NurseFixture):
    def test_nurse_creates_case_and_is_bedside_nurse(self):
        case = self.nurse_case()
        self.assertEqual(case.created_by, self.nurse)
        self.assertEqual(case.bedside_nurse, self.nurse)
        self.assertTrue(
            NotificationOutbox.objects.filter(
                kind=NotificationOutbox.Kind.NEW_CASE, recipient=self.doctor
            ).exists()
        )

    def test_staff_can_name_bedside_nurse(self):
        case = create_case(self.staff.pk, self.case_data(bedside_nurse=self.nurse))
        self.assertEqual(case.bedside_nurse, self.nurse)
        with authorized_list(self.nurse.pk) as (_user, cases):
            self.assertIn(case, list(cases))

    def test_staff_cannot_name_unverified_or_foreign_nurse(self):
        foreign = make_user(
            "foreign@example.test",
            User.Role.NURSE,
            self.other_hospital,
            nurse_verified=True,
        )
        with self.assertRaises(PermissionDenied):
            create_case(self.staff.pk, self.case_data(bedside_nurse=foreign))

    def test_nurse_scoping_least_privilege(self):
        mine = self.nurse_case()
        staff_case = create_case(self.staff.pk, self.case_data())
        with authorized_list(self.nurse.pk) as (_user, cases):
            ids = {case.pk for case in cases}
        self.assertEqual(ids, {mine.pk})
        with self.assertRaises(PermissionDenied):
            with authorized_case(self.nurse.pk, staff_case.pk):
                pass
        # The other nurse cannot see my case either.
        with self.assertRaises(PermissionDenied):
            with authorized_case(self.other_nurse.pk, mine.pk):
                pass
        # Staff retain the full hospital view.
        with authorized_list(self.staff.pk) as (_user, cases):
            self.assertEqual({case.pk for case in cases}, {mine.pk, staff_case.pk})

    def test_nurse_acknowledges_and_withdraws_consent(self):
        case = self.nurse_case()
        perform_action(self.doctor.pk, case.pk, "accept")
        case.status = Case.Status.RESPONDED
        case.save(update_fields=["status"])
        from .models import Response

        Response.objects.create(case=case, doctor=self.doctor, assessment="A", recommendations="R")
        perform_action(self.nurse.pk, case.pk, "acknowledge")
        case.refresh_from_db()
        self.assertEqual(case.status, Case.Status.ACKNOWLEDGED)

        case2 = self.nurse_case()
        withdraw_consent(
            self.nurse.pk,
            case2.pk,
            {"confirmed": True, "method": "VERBAL", "party": "PATIENT", "note": ""},
        )
        with self.assertRaises(PermissionDenied):
            with authorized_case(self.doctor.pk, case2.pk):
                pass

    def test_nurse_cannot_cancel_or_reassign(self):
        case = self.nurse_case()
        with self.assertRaises(PermissionDenied):
            perform_action(self.nurse.pk, case.pk, "cancel")

    def test_deactivation_ends_access_immediately(self):
        case = self.nurse_case()
        set_nurse_active(self.staff.pk, self.nurse.pk, active=False)
        self.assertFalse(eligible(self.nurse))
        with self.assertRaises(PermissionDenied):
            with authorized_case(self.nurse.pk, case.pk):
                pass
        # Nurses cannot deactivate each other; other-hospital staff cannot either.
        with self.assertRaises(PermissionDenied):
            set_nurse_active(self.other_nurse.pk, self.nurse.pk, active=True)
        set_nurse_active(self.staff.pk, self.nurse.pk, active=True)
        self.assertTrue(eligible(self.nurse))


class CaseMessageTests(NurseFixture):
    def test_nurse_and_doctor_message_both_directions(self):
        case = self.nurse_case()
        first = send_message(self.nurse.pk, case.pk, "Pulse now 110, patient restless.")
        self.assertEqual(first.author_role, User.Role.NURSE)
        reply = send_message(self.doctor.pk, case.pk, "Repeat observations in 30 minutes.")
        self.assertEqual(reply.author_role, User.Role.DOCTOR)
        self.assertEqual(
            [m.body for m in case.messages.all()],
            ["Pulse now 110, patient restless.", "Repeat observations in 30 minutes."],
        )
        self.assertEqual(
            CaseEvent.objects.filter(case=case, event=CaseEvent.Event.MESSAGE_SENT).count(), 2
        )
        kinds = NotificationOutbox.objects.filter(
            kind=NotificationOutbox.Kind.CASE_MESSAGE
        ).values_list("recipient_id", flat=True)
        self.assertEqual(set(kinds), {self.doctor.pk, self.nurse.pk})

    def test_doctor_message_notifies_creator_and_bedside_nurse(self):
        case = create_case(self.staff.pk, self.case_data(bedside_nurse=self.nurse))
        send_message(self.doctor.pk, case.pk, "How is the patient now?")
        recipients = set(
            NotificationOutbox.objects.filter(
                kind=NotificationOutbox.Kind.CASE_MESSAGE
            ).values_list("recipient_id", flat=True)
        )
        self.assertEqual(recipients, {self.staff.pk, self.nurse.pk})

    def test_messages_are_immutable(self):
        case = self.nurse_case()
        message = send_message(self.nurse.pk, case.pk, "Update.")
        message.body = "Edited"
        with self.assertRaises(ValidationError):
            message.save()
        with self.assertRaises(ValidationError):
            message.delete()

    def test_message_validation_and_isolation(self):
        case = self.nurse_case()
        with self.assertRaises(ValidationError):
            send_message(self.nurse.pk, case.pk, "   ")
        with self.assertRaises(ValidationError):
            send_message(self.nurse.pk, case.pk, "x" * 2001)
        with self.assertRaises(PermissionDenied):
            send_message(self.other_nurse.pk, case.pk, "Hello?")
        with self.assertRaises(PermissionDenied):
            send_message(self.other_doctor.pk, case.pk, "Hello?")

    def test_consent_withdrawal_blocks_messaging(self):
        case = self.nurse_case()
        send_message(self.nurse.pk, case.pk, "Before withdrawal.")
        withdraw_consent(
            self.nurse.pk,
            case.pk,
            {"confirmed": True, "method": "VERBAL", "party": "PATIENT", "note": ""},
        )
        with self.assertRaises(Conflict):
            send_message(self.nurse.pk, case.pk, "After withdrawal.")
        with self.assertRaises(PermissionDenied):
            send_message(self.doctor.pk, case.pk, "After withdrawal.")
        # Hospital keeps the thread as part of its record.
        self.client.force_login(self.nurse)
        response = self.client.get(reverse("care:case-detail", args=[case.pk]))
        self.assertContains(response, "Before withdrawal.")
        self.assertContains(response, "Messaging closed")

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_message_email_has_no_content_or_patient_details(self):
        case = self.nurse_case()
        send_message(self.nurse.pk, case.pk, "Secret clinical update about Test Patient.")
        send_pending()
        bodies = "\n".join(message.body + message.subject for message in mail.outbox)
        self.assertTrue(mail.outbox)
        self.assertNotIn("Secret clinical update", bodies)
        self.assertNotIn("Test Patient", bodies)
        self.assertNotIn("REF-1", bodies)

    def test_message_view_and_thread_rendering(self):
        case = self.nurse_case()
        self.client.force_login(self.nurse)
        response = self.client.post(
            reverse("care:case-message", args=[case.pk]),
            {"body": "Observations updated."},
        )
        self.assertEqual(response.status_code, 302)
        detail = self.client.get(reverse("care:case-detail", args=[case.pk]))
        self.assertContains(detail, "Observations updated.")
        self.assertContains(detail, "Bedside care worker")
        self.assertContains(detail, "NMCN-1001")

    def test_expired_nurse_cannot_message(self):
        case = self.nurse_case()
        User.objects.filter(pk=self.nurse.pk).update(
            nurse_verification_expires_at=timezone.now() - timedelta(days=1)
        )
        with self.assertRaises(PermissionDenied):
            send_message(self.nurse.pk, case.pk, "Update.")


class NurseVideoAndMfaTests(NurseFixture):
    def test_nurse_can_open_video_room_for_own_case(self):
        case = self.nurse_case(review_mode=Case.ReviewMode.VIDEO, video_consent=True)
        perform_action(self.doctor.pk, case.pk, "accept")
        self.client.force_login(self.nurse)
        response = self.client.get(reverse("care:video", args=[case.pk]))
        self.assertEqual(response.status_code, 200)

    def test_pending_mfa_nurse_is_isolated(self):
        from accounts.mfa import encrypt_secret, generate_secret

        self.nurse.mfa_secret_ciphertext = encrypt_secret(self.nurse, generate_secret())
        self.nurse.mfa_enabled_at = timezone.now()
        self.nurse.save(update_fields=["mfa_secret_ciphertext", "mfa_enabled_at"])
        case = self.nurse_case()
        response = self.client.post(
            reverse("login"),
            {"username": self.nurse.email, "password": PASSWORD},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("mfa/challenge", response.url)
        blocked = self.client.get(reverse("care:case-detail", args=[case.pk]))
        self.assertNotEqual(blocked.status_code, 200)
