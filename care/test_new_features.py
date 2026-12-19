"""Corrections, consent withdrawal and licence expiry; fictional records only."""

from datetime import timedelta

from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Hospital, LocumLink, User

from .forms import CaseForm
from .models import Case, CaseEvent, Response, ResponseCorrection, VideoSession
from .services import (
    Conflict,
    add_correction,
    authorized_case,
    authorized_list,
    create_case,
    finalize_response,
    perform_action,
    withdraw_consent,
)
from .updates import case_revision


class NewFeatureFixture(TestCase):
    password = "Fictional-passphrase-42!"

    def setUp(self):
        cache.clear()
        self.hospital = Hospital.objects.create(name="Fictional Cedar", is_approved=True)
        self.other_hospital = Hospital.objects.create(name="Fictional Elm", is_approved=True)
        self.staff = User.objects.create_user(
            email="cedar@example.test",
            password=self.password,
            first_name="Cedar Team",
            role=User.Role.STAFF,
            hospital=self.hospital,
            email_verified_at=timezone.now(),
        )
        self.other_staff = User.objects.create_user(
            email="elm@example.test",
            password=self.password,
            role=User.Role.STAFF,
            hospital=self.other_hospital,
            email_verified_at=timezone.now(),
        )
        self.doctor = User.objects.create_user(
            email="doctor@example.test",
            password=self.password,
            first_name="Fictional Doctor",
            role=User.Role.DOCTOR,
            email_verified_at=timezone.now(),
            doctor_verified=True,
            registration_number="FICTIONAL-001",
        )
        self.other_doctor = User.objects.create_user(
            email="other@example.test",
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

    def case_data(self, **overrides):
        data = {
            "doctor": self.doctor,
            "patient_name": "Fictional Adult",
            "patient_reference": "SYNTHETIC-42",
            "age_years": 42,
            "presenting_complaint": "Fictional review request.",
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
        return data

    def new_case(self, **overrides):
        return create_case(self.staff.pk, self.case_data(**overrides))

    def responded_case(self, acknowledge=False):
        case = self.new_case()
        perform_action(self.doctor.pk, case.pk, "accept")
        finalize_response(
            self.doctor.pk,
            case.pk,
            {
                "assessment": "Original assessment.",
                "recommendations": "Original recommendations.",
                "follow_up": "",
                "escalation": "",
                "current_password": self.password,
                "attestation": True,
            },
        )
        if acknowledge:
            perform_action(self.staff.pk, case.pk, "acknowledge")
        case.refresh_from_db()
        return case

    def correction_data(self, **overrides):
        data = {
            "reason": "Dose was transcribed incorrectly.",
            "correction": "Use the corrected fictional dose.",
            "attestation": True,
            "current_password": self.password,
        }
        data.update(overrides)
        return data

    def withdrawal_data(self, **overrides):
        data = {
            "method": Case.ConsentMethod.VERBAL,
            "party": Case.ConsentParty.PATIENT,
            "note": "Fictional withdrawal note.",
            "confirmed": True,
        }
        data.update(overrides)
        return data


class CorrectionTests(NewFeatureFixture):
    def test_correction_is_append_only_and_requires_reacknowledgement(self):
        case = self.responded_case(acknowledge=True)
        original = Response.objects.get(case=case)
        correction = add_correction(self.doctor.pk, case.pk, self.correction_data())
        case.refresh_from_db()
        original.refresh_from_db()
        self.assertEqual(original.assessment, "Original assessment.")
        self.assertEqual(case.status, Case.Status.RESPONDED)
        self.assertIsNone(case.acknowledged_at)
        self.assertIsNone(correction.acknowledged_at)
        self.assertTrue(
            case.events.filter(event=CaseEvent.Event.CORRECTION_ADDED, actor=self.doctor).exists()
        )
        perform_action(self.staff.pk, case.pk, "acknowledge")
        correction.refresh_from_db()
        case.refresh_from_db()
        self.assertEqual(case.status, Case.Status.ACKNOWLEDGED)
        self.assertIsNotNone(correction.acknowledged_at)
        self.assertEqual(correction.acknowledged_by_id, self.staff.pk)

    def test_correction_cannot_be_edited_or_deleted(self):
        case = self.responded_case()
        correction = add_correction(self.doctor.pk, case.pk, self.correction_data())
        correction.correction = "Rewritten."
        with self.assertRaises(ValidationError):
            correction.save()
        with self.assertRaises(ValidationError):
            correction.delete()
        self.assertEqual(
            ResponseCorrection.objects.get(pk=correction.pk).correction,
            "Use the corrected fictional dose.",
        )

    def test_only_responding_doctor_with_password_can_correct(self):
        case = self.responded_case()
        with self.assertRaises(PermissionDenied):
            add_correction(self.staff.pk, case.pk, self.correction_data())
        with self.assertRaises(PermissionDenied):
            add_correction(self.other_doctor.pk, case.pk, self.correction_data())
        with self.assertRaises(ValidationError):
            add_correction(self.doctor.pk, case.pk, self.correction_data(current_password="wrong"))
        with self.assertRaises(ValidationError):
            add_correction(self.doctor.pk, case.pk, self.correction_data(attestation=False))
        self.assertFalse(ResponseCorrection.objects.exists())

    def test_correction_before_response_is_a_conflict(self):
        case = self.new_case()
        perform_action(self.doctor.pk, case.pk, "accept")
        with self.assertRaises(Conflict):
            add_correction(self.doctor.pk, case.pk, self.correction_data())

    def test_correction_http_journey_and_update_marker_changes(self):
        case = self.responded_case(acknowledge=True)
        before = case_revision(self.staff.pk, case)
        self.client.force_login(self.doctor)
        response = self.client.post(
            reverse("care:case-correct", args=[case.pk]), self.correction_data()
        )
        self.assertRedirects(response, reverse("care:case-detail", args=[case.pk]))
        case.refresh_from_db()
        self.assertNotEqual(before, case_revision(self.staff.pk, case))
        self.client.force_login(self.staff)
        detail = self.client.get(reverse("care:case-detail", args=[case.pk]))
        self.assertContains(detail, "Use the corrected fictional dose.")
        self.assertContains(detail, "Awaiting hospital acknowledgement")
        self.assertContains(detail, "Original assessment.")


class ConsentWithdrawalTests(NewFeatureFixture):
    def test_withdrawal_blocks_doctor_but_preserves_hospital_record(self):
        case = self.responded_case()
        withdraw_consent(self.staff.pk, case.pk, self.withdrawal_data())
        case.refresh_from_db()
        self.assertTrue(case.consent_withdrawn)
        self.assertEqual(case.consent_withdrawn_by_id, self.staff.pk)
        self.assertTrue(
            case.events.filter(event=CaseEvent.Event.CONSENT_WITHDRAWN, actor=self.staff).exists()
        )
        with self.assertRaises(PermissionDenied):
            with authorized_case(self.doctor.pk, case.pk):
                pass
        with authorized_case(self.staff.pk, case.pk) as (_user, retained, _link):
            self.assertEqual(retained.patient_name, "Fictional Adult")
            self.assertTrue(Response.objects.filter(case=retained).exists())
        with authorized_list(self.doctor.pk) as (_user, cases):
            self.assertNotIn(case.pk, list(cases.values_list("pk", flat=True)))
        # Hospital can still acknowledge the response it already received.
        perform_action(self.staff.pk, case.pk, "acknowledge")
        case.refresh_from_db()
        self.assertEqual(case.status, Case.Status.ACKNOWLEDGED)

    def test_withdrawal_blocks_accept_response_upload_and_correction(self):
        pending = self.new_case()
        withdraw_consent(self.staff.pk, pending.pk, self.withdrawal_data())
        with self.assertRaises(PermissionDenied):
            perform_action(self.doctor.pk, pending.pk, "accept")

        responded = self.responded_case()
        withdraw_consent(self.staff.pk, responded.pk, self.withdrawal_data())
        with self.assertRaises(PermissionDenied):
            add_correction(self.doctor.pk, responded.pk, self.correction_data())

        self.client.force_login(self.staff)
        detail = self.client.get(reverse("care:case-detail", args=[pending.pk]))
        self.assertContains(detail, "Consent withdrawn")
        self.assertNotContains(detail, "Upload report")

    def test_only_owning_hospital_can_withdraw_and_only_once(self):
        case = self.new_case()
        with self.assertRaises(PermissionDenied):
            withdraw_consent(self.other_staff.pk, case.pk, self.withdrawal_data())
        with self.assertRaises(PermissionDenied):
            withdraw_consent(self.doctor.pk, case.pk, self.withdrawal_data())
        with self.assertRaises(ValidationError):
            withdraw_consent(self.staff.pk, case.pk, self.withdrawal_data(confirmed=False))
        withdraw_consent(self.staff.pk, case.pk, self.withdrawal_data())
        with self.assertRaises(Conflict):
            withdraw_consent(self.staff.pk, case.pk, self.withdrawal_data())

    def test_withdrawal_ends_active_video_for_cleanup(self):
        case = self.new_case(review_mode=Case.ReviewMode.VIDEO, video_consent=True)
        perform_action(self.doctor.pk, case.pk, "accept")
        session = VideoSession.objects.create(
            case=case, started_by=self.doctor, room_name="fictional-room"
        )
        withdraw_consent(self.staff.pk, case.pk, self.withdrawal_data())
        session.refresh_from_db()
        self.assertIsNotNone(session.ended_at)
        self.assertEqual(session.cleanup_state, VideoSession.CleanupState.PENDING)
        self.assertTrue(case.events.filter(event=CaseEvent.Event.VIDEO_ENDED).exists())

    def test_child_withdrawal_must_be_by_representative(self):
        case = self.new_case(age_years=10, consent_party=Case.ConsentParty.REPRESENTATIVE)
        with self.assertRaises(ValidationError):
            withdraw_consent(self.staff.pk, case.pk, self.withdrawal_data())
        withdraw_consent(
            self.staff.pk,
            case.pk,
            self.withdrawal_data(party=Case.ConsentParty.REPRESENTATIVE),
        )
        self.assertTrue(Case.objects.get(pk=case.pk).consent_withdrawn)

    def test_withdrawal_http_requires_staff_and_post(self):
        case = self.new_case()
        self.client.force_login(self.doctor)
        self.assertEqual(
            self.client.post(
                reverse("care:case-withdraw-consent", args=[case.pk]), self.withdrawal_data()
            ).status_code,
            403,
        )
        self.client.force_login(self.staff)
        self.assertEqual(
            self.client.get(reverse("care:case-withdraw-consent", args=[case.pk])).status_code,
            405,
        )
        response = self.client.post(
            reverse("care:case-withdraw-consent", args=[case.pk]), self.withdrawal_data()
        )
        self.assertRedirects(response, reverse("care:case-detail", args=[case.pk]))


class LicenceExpiryCaseTests(NewFeatureFixture):
    def expire_doctor(self):
        User.objects.filter(pk=self.doctor.pk).update(
            doctor_verified_at=timezone.now() - timedelta(days=400),
            doctor_verification_expires_at=timezone.now() - timedelta(days=1),
        )

    def test_expired_doctor_not_offered_and_cannot_be_selected(self):
        self.expire_doctor()
        form = CaseForm(user=self.staff)
        self.assertNotIn(self.doctor, list(form.fields["doctor"].queryset))
        with self.assertRaises(PermissionDenied):
            self.new_case()

    def test_expired_doctor_cannot_accept_or_respond(self):
        case = self.new_case()
        self.expire_doctor()
        with self.assertRaises(PermissionDenied):
            perform_action(self.doctor.pk, case.pk, "accept")

        User.objects.filter(pk=self.doctor.pk).update(
            doctor_verification_expires_at=timezone.now() + timedelta(days=30)
        )
        perform_action(self.doctor.pk, case.pk, "accept")
        self.expire_doctor()
        with self.assertRaises(PermissionDenied):
            finalize_response(
                self.doctor.pk,
                case.pk,
                {
                    "assessment": "A",
                    "recommendations": "R",
                    "follow_up": "",
                    "escalation": "",
                    "current_password": self.password,
                    "attestation": True,
                },
            )

    def test_doctor_without_recorded_expiry_still_works(self):
        case = self.new_case()
        perform_action(self.doctor.pk, case.pk, "accept")
        case.refresh_from_db()
        self.assertEqual(case.status, Case.Status.IN_REVIEW)
