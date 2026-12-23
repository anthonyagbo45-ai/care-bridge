"""Hospital-change (transfer) request tests.

John's design: a user who changes hospital changes it in the app, and
the other hospital approves — or the admin approves ("Let anyone of us
approve"). First decision wins.
"""

from datetime import timedelta

from django.contrib import admin as django_admin
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from care.models import Case
from care.services import authorized_case, authorized_list, create_case

from .admin import HospitalTransferRequestAdmin
from .models import Hospital, HospitalTransferRequest, LocumLink, User
from .services import (
    cancel_hospital_transfer,
    decide_hospital_transfer,
    pending_transfer,
    request_hospital_transfer,
)

PASSWORD = "Transfer-test-password-42!"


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


class TransferFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.old = Hospital.objects.create(name="Riverside Hospital", is_approved=True)
        cls.new = Hospital.objects.create(name="Hill Hospital", is_approved=True)
        cls.third = Hospital.objects.create(name="Valley Clinic", is_approved=True)
        cls.unapproved = Hospital.objects.create(name="Typed Hospital", is_approved=False)
        cls.old_staff = make_user("oldstaff@example.test", User.Role.STAFF, cls.old)
        cls.new_staff = make_user("newstaff@example.test", User.Role.STAFF, cls.new)
        cls.third_staff = make_user("thirdstaff@example.test", User.Role.STAFF, cls.third)
        cls.nurse = make_user(
            "nurse@example.test",
            User.Role.NURSE,
            cls.old,
            registration_number="NMCN-1001",
            nurse_verified=True,
            nurse_verified_at=timezone.now(),
            nurse_verification_expires_at=timezone.now() + timedelta(days=365),
            verification_reference="Register check",
        )
        cls.doctor = make_user(
            "doctor@example.test",
            User.Role.DOCTOR,
            registration_number="MDCN-2001",
            doctor_verified=True,
        )
        cls.owner = make_user(
            "owner@example.test", User.Role.STAFF, is_staff=True, is_superuser=True
        )
        LocumLink.objects.create(
            hospital=cls.old,
            doctor=cls.doctor,
            invited_by=cls.old_staff,
            state=LocumLink.State.ACTIVE,
            accepted_at=timezone.now(),
        )

    def setUp(self):
        cache.clear()

    def request_move(self, user=None, destination=None):
        return request_hospital_transfer((user or self.nurse).pk, (destination or self.new).pk)


class RequestTests(TransferFixture):
    def test_request_created_and_user_stays_until_approved(self):
        transfer = self.request_move()
        self.assertEqual(transfer.state, HospitalTransferRequest.State.PENDING)
        self.assertEqual(transfer.from_hospital, self.old)
        self.assertEqual(transfer.to_hospital, self.new)
        self.nurse.refresh_from_db()
        self.assertEqual(self.nurse.hospital, self.old)
        self.assertEqual(pending_transfer(self.nurse.pk).pk, transfer.pk)

    def test_duplicate_pending_blocked(self):
        self.request_move()
        with self.assertRaises(ValidationError):
            self.request_move(destination=self.third)
        self.assertEqual(
            HospitalTransferRequest.objects.filter(
                user=self.nurse, state=HospitalTransferRequest.State.PENDING
            ).count(),
            1,
        )

    def test_doctor_cannot_request(self):
        with self.assertRaises(PermissionDenied):
            request_hospital_transfer(self.doctor.pk, self.new.pk)

    def test_same_hospital_rejected(self):
        with self.assertRaises(ValidationError):
            self.request_move(destination=self.old)

    def test_unapproved_destination_rejected(self):
        with self.assertRaises(ValidationError):
            self.request_move(destination=self.unapproved)

    def test_user_at_unapproved_hospital_can_request(self):
        chew = make_user(
            "chew@example.test",
            User.Role.CHEW,
            self.unapproved,
            registration_number="CHPRBN-1",
            chw_verified=True,
            chw_verification_expires_at=timezone.now() + timedelta(days=365),
        )
        transfer = request_hospital_transfer(chew.pk, self.new.pk)
        self.assertEqual(transfer.from_hospital, self.unapproved)

    def test_staff_can_request(self):
        transfer = request_hospital_transfer(self.old_staff.pk, self.new.pk)
        self.assertEqual(transfer.state, HospitalTransferRequest.State.PENDING)


class DecisionTests(TransferFixture):
    def test_destination_staff_approve_moves_user(self):
        transfer = self.request_move()
        decide_hospital_transfer(self.new_staff.pk, transfer.pk, approve=True)
        self.nurse.refresh_from_db()
        transfer.refresh_from_db()
        self.assertEqual(self.nurse.hospital, self.new)
        self.assertEqual(transfer.state, HospitalTransferRequest.State.APPROVED)
        self.assertEqual(transfer.decided_by, self.new_staff)
        self.assertIsNotNone(transfer.decided_at)
        # Professional-registration verification carries over.
        self.assertTrue(self.nurse.nurse_verified)
        self.assertTrue(self.nurse.registration_current())

    def test_admin_approve_moves_user(self):
        transfer = self.request_move()
        decide_hospital_transfer(self.owner.pk, transfer.pk, approve=True)
        self.nurse.refresh_from_db()
        self.assertEqual(self.nurse.hospital, self.new)

    def test_first_decision_wins(self):
        transfer = self.request_move()
        decide_hospital_transfer(self.owner.pk, transfer.pk, approve=False)
        with self.assertRaises(ValidationError):
            decide_hospital_transfer(self.new_staff.pk, transfer.pk, approve=True)
        self.nurse.refresh_from_db()
        self.assertEqual(self.nurse.hospital, self.old)

    def test_reject_keeps_user_and_allows_new_request(self):
        transfer = self.request_move()
        decide_hospital_transfer(self.new_staff.pk, transfer.pk, approve=False)
        self.nurse.refresh_from_db()
        self.assertEqual(self.nurse.hospital, self.old)
        again = self.request_move(destination=self.third)
        self.assertEqual(again.state, HospitalTransferRequest.State.PENDING)

    def test_other_hospital_staff_cannot_approve(self):
        transfer = self.request_move()
        with self.assertRaises(PermissionDenied):
            decide_hospital_transfer(self.third_staff.pk, transfer.pk, approve=True)
        with self.assertRaises(PermissionDenied):
            decide_hospital_transfer(self.old_staff.pk, transfer.pk, approve=True)
        with self.assertRaises(PermissionDenied):
            decide_hospital_transfer(self.doctor.pk, transfer.pk, approve=True)

    def test_approval_reactivates_deactivated_user(self):
        transfer = self.request_move()
        User.objects.filter(pk=self.nurse.pk).update(is_active=False)
        decide_hospital_transfer(self.new_staff.pk, transfer.pk, approve=True)
        self.nurse.refresh_from_db()
        self.assertTrue(self.nurse.is_active)
        self.assertEqual(self.nurse.hospital, self.new)

    def test_cancel_then_request_again(self):
        self.request_move()
        cancel_hospital_transfer(self.nurse.pk)
        self.assertIsNone(pending_transfer(self.nurse.pk))
        self.nurse.refresh_from_db()
        self.assertEqual(self.nurse.hospital, self.old)
        self.assertEqual(self.request_move().state, HospitalTransferRequest.State.PENDING)

    def test_old_cases_inaccessible_after_move(self):
        case = create_case(
            self.nurse.pk,
            {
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
            },
        )
        transfer = self.request_move()
        decide_hospital_transfer(self.new_staff.pk, transfer.pk, approve=True)
        with authorized_list(self.nurse.pk) as (_user, cases):
            self.assertNotIn(case.pk, [c.pk for c in cases])
        with self.assertRaises(PermissionDenied):
            with authorized_case(self.nurse.pk, case.pk):
                pass
        # The case itself stays with the old hospital.
        case.refresh_from_db()
        self.assertEqual(case.hospital, self.old)


class PageTests(TransferFixture):
    def test_security_page_shows_change_hospital_and_pending(self):
        self.client.force_login(self.nurse)
        response = self.client.get(reverse("accounts:security"))
        self.assertContains(response, "Change my hospital")
        self.assertContains(response, "Riverside Hospital")
        self.assertContains(response, "Hill Hospital")
        self.assertNotContains(response, "Typed Hospital")
        response = self.client.post(
            reverse("accounts:hospital-transfer"), {"to_hospital": str(self.new.pk)}
        )
        self.assertEqual(response.status_code, 302)
        response = self.client.get(reverse("accounts:security"))
        self.assertContains(response, "Waiting for approval")
        self.assertContains(response, "Cancel this request")
        self.client.post(reverse("accounts:hospital-transfer-cancel"))
        self.assertIsNone(pending_transfer(self.nurse.pk))

    def test_doctor_security_page_has_no_transfer(self):
        self.client.force_login(self.doctor)
        response = self.client.get(reverse("accounts:security"))
        self.assertNotContains(response, "Change my hospital")

    def test_care_team_shows_incoming_and_approves(self):
        transfer = self.request_move()
        self.client.force_login(self.new_staff)
        response = self.client.get(reverse("accounts:care-team"))
        self.assertContains(response, "People asking to join Hill Hospital")
        self.assertContains(response, "NMCN-1001")
        self.assertContains(response, "Riverside Hospital")
        response = self.client.post(
            reverse(
                "accounts:hospital-transfer-decide",
                kwargs={"transfer_id": transfer.pk, "action": "approve"},
            )
        )
        self.assertEqual(response.status_code, 302)
        self.nurse.refresh_from_db()
        self.assertEqual(self.nurse.hospital, self.new)

    def test_other_hospital_care_team_cannot_decide(self):
        transfer = self.request_move()
        self.client.force_login(self.third_staff)
        response = self.client.get(reverse("accounts:care-team"))
        self.assertNotContains(response, "People asking to join")
        response = self.client.post(
            reverse(
                "accounts:hospital-transfer-decide",
                kwargs={"transfer_id": transfer.pk, "action": "approve"},
            )
        )
        self.assertEqual(response.status_code, 403)
        self.nurse.refresh_from_db()
        self.assertEqual(self.nurse.hospital, self.old)

    def test_owner_admin_action_approves(self):
        transfer = self.request_move()
        model_admin = HospitalTransferRequestAdmin(HospitalTransferRequest, django_admin.site)
        request = RequestFactory().post("/owner/")
        request.user = self.owner
        from django.contrib.messages.storage.fallback import FallbackStorage

        request.session = {}
        request._messages = FallbackStorage(request)
        model_admin.approve_transfers(
            request, HospitalTransferRequest.objects.filter(pk=transfer.pk)
        )
        self.nurse.refresh_from_db()
        self.assertEqual(self.nurse.hospital, self.new)
