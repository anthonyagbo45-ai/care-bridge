"""CHO/CHEW roles, doctor specialty and per-role dashboard tests."""

from datetime import timedelta

from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.forms import AdminUserChangeForm, RegistrationForm, SpecialtyForm
from accounts.models import Hospital, LocumLink, User
from accounts.services import eligible, set_care_worker_active

from .forms import CaseForm
from .models import Case
from .services import authorized_case, authorized_list, create_case, send_message

PASSWORD = "CareBridge-Test-2026!"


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


def verified_chw(email, role, hospital, number):
    return make_user(
        email,
        role,
        hospital,
        registration_number=number,
        chw_verified=True,
        chw_verified_at=timezone.now(),
        chw_verification_expires_at=timezone.now() + timedelta(days=365),
        verification_reference="CHPRBN register check",
    )


class CommunityFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.hospital = Hospital.objects.create(name="Riverside Facility", is_approved=True)
        cls.other_hospital = Hospital.objects.create(name="Hill Facility", is_approved=True)
        cls.staff = make_user("staff@example.test", User.Role.STAFF, cls.hospital)
        cls.cho = verified_chw("cho@example.test", User.Role.CHO, cls.hospital, "CHPRBN-CHO-1")
        cls.chew = verified_chw("chew@example.test", User.Role.CHEW, cls.hospital, "CHPRBN-CHEW-1")
        cls.other_chew = verified_chw(
            "chew2@example.test", User.Role.CHEW, cls.other_hospital, "CHPRBN-CHEW-2"
        )
        cls.nurse = make_user(
            "nurse@example.test",
            User.Role.NURSE,
            cls.hospital,
            registration_number="NMCN-1001",
            nurse_verified=True,
            nurse_verification_expires_at=timezone.now() + timedelta(days=365),
        )
        cls.doctor = make_user(
            "doctor@example.test",
            User.Role.DOCTOR,
            registration_number="MDCN-2001",
            doctor_verified=True,
            specialty=User.Specialty.PAEDIATRICS,
        )
        cls.surgeon = make_user(
            "surgeon@example.test",
            User.Role.DOCTOR,
            registration_number="MDCN-2002",
            doctor_verified=True,
            specialty=User.Specialty.GENERAL_SURGERY,
        )
        cls.legacy_doctor = make_user(
            "legacy@example.test",
            User.Role.DOCTOR,
            registration_number="MDCN-2003",
            doctor_verified=True,
        )
        for doctor in (cls.doctor, cls.surgeon, cls.legacy_doctor):
            LocumLink.objects.create(
                hospital=cls.hospital,
                doctor=doctor,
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


class ChwRegistrationTests(CommunityFixture):
    def form_data(self, role, **overrides):
        data = {
            "full_name": "Community Worker",
            "email": f"{role.lower()}-new@example.test",
            "role": role,
            "hospital": self.hospital.pk,
            "registration_number": "CHPRBN-9001",
            "password1": PASSWORD,
            "password2": PASSWORD,
        }
        data.update(overrides)
        return data

    def test_cho_and_chew_register_at_approved_facility_unverified(self):
        for role in (User.Role.CHO, User.Role.CHEW):
            with self.subTest(role=role):
                form = RegistrationForm(self.form_data(role))
                self.assertTrue(form.is_valid(), form.errors)
                user = form.save()
                self.assertEqual(user.role, role)
                self.assertEqual(user.hospital, self.hospital)
                self.assertFalse(user.chw_verified)
                self.assertFalse(eligible(user))

    def test_chw_registration_requires_facility_and_chprbn_number(self):
        form = RegistrationForm(self.form_data(User.Role.CHEW, hospital="", registration_number=""))
        self.assertFalse(form.is_valid())
        self.assertIn("hospital", form.errors)
        self.assertIn("registration_number", form.errors)
        self.assertIn("CHPRBN", str(form.errors["registration_number"]))

    def test_chw_cannot_register_at_unapproved_facility(self):
        unapproved = Hospital.objects.create(name="Pending Facility", is_approved=False)
        form = RegistrationForm(self.form_data(User.Role.CHO, hospital=unapproved.pk))
        self.assertFalse(form.is_valid())
        self.assertIn("hospital", form.errors)

    def test_verified_chw_eligible_expired_and_unverified_not(self):
        self.assertTrue(eligible(self.cho))
        self.assertTrue(eligible(self.chew))
        User.objects.filter(pk=self.chew.pk).update(
            chw_verification_expires_at=timezone.now() - timedelta(days=1)
        )
        self.assertFalse(eligible(self.chew))
        with self.assertRaises(PermissionDenied):
            create_case(self.chew.pk, self.case_data())
        unverified = make_user(
            "pending-cho@example.test",
            User.Role.CHO,
            self.hospital,
            registration_number="CHPRBN-9002",
        )
        self.assertFalse(eligible(unverified))
        with self.assertRaises(PermissionDenied):
            create_case(unverified.pk, self.case_data())

    def test_owner_verification_requires_reference_and_future_expiry(self):
        base = {
            "email": self.chew.email,
            "first_name": self.chew.first_name,
            "role": User.Role.CHEW,
            "hospital": self.hospital.pk,
            "registration_number": "CHPRBN-CHEW-1",
            "chw_verified": "1",
            "date_joined": timezone.now(),
        }
        form = AdminUserChangeForm(data=base, instance=self.chew)
        self.assertFalse(form.is_valid())
        self.assertIn("verification_reference", form.errors)
        self.assertIn("chw_verification_expires_at", form.errors)
        form = AdminUserChangeForm(
            data={
                **base,
                "verification_reference": "Register check",
                "chw_verification_expires_at": timezone.now() - timedelta(days=1),
            },
            instance=self.chew,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("chw_verification_expires_at", form.errors)

    def test_staff_deactivates_and_reactivates_chw_immediately(self):
        set_care_worker_active(self.staff.pk, self.chew.pk, active=False)
        self.chew.refresh_from_db()
        self.assertFalse(self.chew.is_active)
        self.assertFalse(eligible(self.chew))
        with self.assertRaises(PermissionDenied):
            create_case(self.chew.pk, self.case_data())
        set_care_worker_active(self.staff.pk, self.chew.pk, active=True)
        self.assertTrue(eligible(self.chew))

    def test_staff_cannot_deactivate_other_facility_worker(self):
        with self.assertRaises(PermissionDenied):
            set_care_worker_active(self.staff.pk, self.other_chew.pk, active=False)

    def test_care_team_page_lists_all_bedside_roles(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("accounts:care-team"))
        self.assertContains(response, "Your care team")
        self.assertContains(response, "Community Health Officer (CHO)")
        self.assertContains(response, "Community Health Extension Worker (CHEW)")
        self.assertContains(response, "CHPRBN CHPRBN-CHO-1")
        self.assertContains(response, "NMCN NMCN-1001")


class ChwCaseTests(CommunityFixture):
    def test_chew_creates_referral_and_is_bedside_worker(self):
        case = create_case(self.chew.pk, self.case_data())
        self.assertEqual(case.created_by, self.chew)
        self.assertEqual(case.bedside_nurse, self.chew)

    def test_cho_creates_case_and_messages_doctor(self):
        case = create_case(self.cho.pk, self.case_data())
        message = send_message(self.cho.pk, case.pk, "Observations updated.")
        self.assertEqual(message.author_role, User.Role.CHO)
        reply = send_message(self.doctor.pk, case.pk, "Thank you, continue monitoring.")
        self.assertEqual(reply.author_role, User.Role.DOCTOR)

    def test_chw_scoping_isolation(self):
        chew_case = create_case(self.chew.pk, self.case_data(patient_name="Chew Patient"))
        create_case(self.nurse.pk, self.case_data(patient_name="Nurse Patient"))
        with authorized_list(self.chew.pk) as (_user, cases):
            self.assertEqual([case.pk for case in cases], [chew_case.pk])
        # CHO supervision is aggregate-only: no access to the CHEW's case.
        with self.assertRaises(PermissionDenied):
            with authorized_case(self.cho.pk, chew_case.pk):
                pass
        with authorized_list(self.cho.pk) as (_user, cases):
            self.assertEqual(list(cases), [])

    def test_staff_can_name_verified_chew_as_bedside_worker(self):
        case = create_case(self.staff.pk, self.case_data(bedside_nurse=self.chew))
        self.assertEqual(case.bedside_nurse, self.chew)
        with authorized_case(self.chew.pk, case.pk) as (_user, scoped, _link):
            self.assertEqual(scoped.pk, case.pk)

    def test_staff_cannot_name_foreign_or_unverified_bedside_worker(self):
        with self.assertRaises(PermissionDenied):
            create_case(self.staff.pk, self.case_data(bedside_nurse=self.other_chew))
        unverified = make_user(
            "unverified-chew@example.test",
            User.Role.CHEW,
            self.hospital,
            registration_number="CHPRBN-9003",
        )
        with self.assertRaises(PermissionDenied):
            create_case(self.staff.pk, self.case_data(bedside_nurse=unverified))

    def test_expired_chw_cannot_message(self):
        case = create_case(self.chew.pk, self.case_data())
        User.objects.filter(pk=self.chew.pk).update(
            chw_verification_expires_at=timezone.now() - timedelta(days=1)
        )
        with self.assertRaises(PermissionDenied):
            send_message(self.chew.pk, case.pk, "Update.")


class SpecialtyTests(CommunityFixture):
    def doctor_data(self, **overrides):
        data = {
            "full_name": "New Doctor",
            "email": "new-doctor@example.test",
            "role": User.Role.DOCTOR,
            "registration_number": "MDCN-9001",
            "password1": PASSWORD,
            "password2": PASSWORD,
        }
        data.update(overrides)
        return data

    def test_doctor_registration_requires_specialty(self):
        form = RegistrationForm(self.doctor_data())
        self.assertFalse(form.is_valid())
        self.assertIn("specialty", form.errors)

    def test_doctor_registration_saves_specialty_and_other_detail(self):
        form = RegistrationForm(
            self.doctor_data(specialty=User.Specialty.OTHER, specialty_detail="Sports Medicine")
        )
        self.assertTrue(form.is_valid(), form.errors)
        user = form.save()
        self.assertEqual(user.specialty_label, "Sports Medicine")
        form = RegistrationForm(self.doctor_data(specialty=User.Specialty.OTHER))
        self.assertFalse(form.is_valid())
        self.assertIn("specialty_detail", form.errors)

    def test_specialty_shown_in_doctor_picker_and_filterable(self):
        form = CaseForm(user=self.chew)
        labels = [label for _value, label in form.fields["doctor"].choices]
        self.assertTrue(any("Paediatrics" in label for label in labels), labels)
        filtered = CaseForm(user=self.chew, specialty=User.Specialty.GENERAL_SURGERY)
        values = [value for value, _label in filtered.fields["doctor"].choices if value]
        self.assertEqual(values, [self.surgeon.pk])

    def test_specialty_filter_on_links_and_case_create_pages(self):
        self.client.force_login(self.staff)
        response = self.client.get(
            reverse("accounts:links"), {"specialty": User.Specialty.PAEDIATRICS}
        )
        self.assertContains(response, "Paediatrics")
        self.assertNotContains(response, "surgeon@example.test")
        response = self.client.get(
            reverse("care:case-create"), {"specialty": User.Specialty.GENERAL_SURGERY}
        )
        self.assertContains(response, "General Surgery")
        self.assertNotContains(response, "Paediatrics ·")

    def test_doctor_can_update_specialty_in_security(self):
        self.client.force_login(self.legacy_doctor)
        response = self.client.get(reverse("accounts:security"))
        self.assertContains(response, "You have not set your specialty yet")
        response = self.client.post(
            reverse("accounts:specialty-update"),
            {"specialty": User.Specialty.EMERGENCY_MEDICINE, "specialty_detail": ""},
        )
        self.assertRedirects(response, reverse("accounts:security"))
        self.legacy_doctor.refresh_from_db()
        self.assertEqual(self.legacy_doctor.specialty_label, "Emergency Medicine")

    def test_legacy_doctor_without_specialty_not_locked_out(self):
        self.assertTrue(eligible(self.legacy_doctor))
        self.client.force_login(self.legacy_doctor)
        response = self.client.get(reverse("care:dashboard"))
        self.assertContains(response, "Set your specialty")
        self.assertContains(response, "Doctor dashboard")

    def test_specialty_form_validation(self):
        self.assertFalse(SpecialtyForm(data={"specialty": "OTHER"}).is_valid())
        self.assertTrue(
            SpecialtyForm(
                data={"specialty": "OTHER", "specialty_detail": "Tropical Medicine"}
            ).is_valid()
        )


class DashboardTests(CommunityFixture):
    def test_login_redirects_to_dashboard_and_next_is_respected(self):
        response = self.client.post(
            reverse("login"), {"username": self.chew.email, "password": PASSWORD}
        )
        self.assertRedirects(response, reverse("care:dashboard"))
        self.client.logout()
        response = self.client.post(
            reverse("login") + "?next=" + reverse("care:case-list"),
            {"username": self.chew.email, "password": PASSWORD},
        )
        self.assertRedirects(response, reverse("care:case-list"))

    def test_each_role_dashboard_title_and_scoped_counts(self):
        create_case(self.chew.pk, self.case_data(patient_name="Chew Patient"))
        create_case(self.nurse.pk, self.case_data(patient_name="Nurse Patient"))
        expectations = [
            (self.doctor, "Doctor dashboard", ["Paediatrics", "Availability"]),
            (self.nurse, "Nurse dashboard", ["Awaiting acknowledgement"]),
            (self.cho, "Community Health Officer (CHO) dashboard", ["CHEW supervision"]),
            (self.chew, "Community Health Extension Worker (CHEW) dashboard", ["referrals"]),
            (self.staff, "Hospital team member dashboard", ["Care team", "Linked doctors"]),
        ]
        for user, title, markers in expectations:
            with self.subTest(role=user.role):
                self.client.force_login(user)
                response = self.client.get(reverse("care:dashboard"))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, title)
                for marker in markers:
                    self.assertContains(response, marker)
                self.client.logout()

    def test_dashboard_counts_do_not_leak_other_facility(self):
        other_staff = make_user("other-staff@example.test", User.Role.STAFF, self.other_hospital)
        LocumLink.objects.create(
            hospital=self.other_hospital,
            doctor=self.doctor,
            invited_by=other_staff,
            state=LocumLink.State.ACTIVE,
            accepted_at=timezone.now(),
        )
        create_case(self.other_chew.pk, self.case_data(patient_name="Secret Patient"))
        self.client.force_login(self.chew)
        response = self.client.get(reverse("care:dashboard"))
        self.assertNotContains(response, "Secret Patient")
        self.client.force_login(self.cho)
        response = self.client.get(reverse("care:dashboard"))
        self.assertNotContains(response, "Secret Patient")
        self.assertNotContains(response, "chew2@example.test")

    def test_cho_dashboard_aggregate_counts_without_patient_details(self):
        create_case(self.chew.pk, self.case_data(patient_name="Chew Patient"))
        self.client.force_login(self.cho)
        response = self.client.get(reverse("care:dashboard"))
        self.assertContains(response, "Cases sent by CHEWs, by status")
        self.assertContains(response, "Awaiting doctor acceptance")
        self.assertNotContains(response, "Chew Patient")

    def test_unverified_chw_dashboard_shows_approval_state(self):
        unverified = make_user(
            "pending-chew@example.test",
            User.Role.CHEW,
            self.hospital,
            registration_number="CHPRBN-9004",
        )
        self.client.force_login(unverified)
        response = self.client.get(reverse("care:dashboard"))
        self.assertContains(response, "Approval in progress")
        self.assertContains(response, "Community Health Extension Worker (CHEW) dashboard")

    def test_mfa_pending_session_cannot_reach_dashboard(self):
        from accounts.mfa import encrypt_secret

        self.chew.mfa_secret_ciphertext = encrypt_secret(self.chew, "JBSWY3DPEHPK3PXP")
        self.chew.mfa_enabled_at = timezone.now()
        self.chew.save(update_fields=["mfa_secret_ciphertext", "mfa_enabled_at"])
        response = self.client.post(
            reverse("login"), {"username": self.chew.email, "password": PASSWORD}
        )
        self.assertIn(reverse("accounts:mfa-challenge"), response["Location"])
        blocked = self.client.get(reverse("care:dashboard"))
        self.assertEqual(blocked.status_code, 302)
        self.assertIn(reverse("accounts:mfa-challenge"), blocked["Location"])
