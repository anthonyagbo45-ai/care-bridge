"""Imaginary test-doctor seeding command tests (pre-production only)."""

from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import Hospital, LocumLink, User
from .services import active_link, eligible


@override_settings(DEBUG=True)
class CreateTestDoctorsTests(TestCase):
    def setUp(self):
        self.hospital = Hospital.objects.create(name="General Hospital, Kano", is_approved=True)
        self.other = Hospital.objects.create(name="City Clinic", is_approved=True)
        self.unapproved = Hospital.objects.create(name="Pending Hospital")
        self.staff = User.objects.create_user(
            email="staff@example.com",
            password="test-password-123",
            first_name="Staff",
            role=User.Role.STAFF,
            hospital=self.hospital,
            email_verified_at=timezone.now(),
        )
        User.objects.create_user(
            email="staff2@example.com",
            password="test-password-123",
            first_name="Staff",
            role=User.Role.STAFF,
            hospital=self.other,
            email_verified_at=timezone.now(),
        )

    def run_command(self, **kwargs):
        out = StringIO()
        call_command("create_test_doctors", stdout=out, **kwargs)
        return out.getvalue()

    def test_creates_three_linked_verified_doctors_per_approved_hospital(self):
        output = self.run_command(password="known-test-password")
        doctors = User.objects.filter(role=User.Role.DOCTOR)
        self.assertEqual(doctors.count(), 6)
        for hospital in (self.hospital, self.other):
            links = LocumLink.objects.filter(hospital=hospital, state=LocumLink.State.ACTIVE)
            self.assertEqual(links.count(), 3)
            for link in links:
                self.assertTrue(eligible(link.doctor))
                self.assertIsNotNone(active_link(hospital.pk, link.doctor.pk))
                self.assertTrue(link.doctor.doctor_verified)
                self.assertIsNotNone(link.doctor.email_verified_at)
                self.assertTrue(link.doctor.registration_number.startswith("TEST-MDCN-"))
                self.assertTrue(link.doctor.check_password("known-test-password"))
        specialties = set(
            doctors.filter(locum_links__hospital=self.hospital).values_list("specialty", flat=True)
        )
        self.assertEqual(len(specialties), 3)
        self.assertIn("General Hospital, Kano: 3 test doctors ready", output)

    def test_unapproved_hospital_is_skipped(self):
        self.run_command(password="known-test-password")
        self.assertFalse(LocumLink.objects.filter(hospital=self.unapproved).exists())
        self.assertFalse(User.objects.filter(email__icontains="pending-hospital").exists())

    def test_idempotent_and_reactivates_link(self):
        self.run_command(password="first-password-123")
        link = LocumLink.objects.filter(hospital=self.hospital).first()
        link.state = LocumLink.State.PENDING
        link.accepted_at = None
        link.save(update_fields=["state", "accepted_at"])
        output = self.run_command(password="second-password-123")
        self.assertEqual(User.objects.filter(role=User.Role.DOCTOR).count(), 6)
        link.refresh_from_db()
        self.assertEqual(link.state, LocumLink.State.ACTIVE)
        self.assertIsNotNone(link.accepted_at)
        # Existing doctors keep their original password.
        self.assertTrue(link.doctor.check_password("first-password-123"))
        self.assertIn("already existed", output)

    def test_no_approved_hospitals_prints_guidance(self):
        Hospital.objects.update(is_approved=False)
        output = self.run_command()
        self.assertIn("No approved hospitals yet", output)
        self.assertIn("/owner/", output)
        self.assertEqual(User.objects.filter(role=User.Role.DOCTOR).count(), 0)

    @override_settings(DEBUG=False)
    def test_refuses_when_debug_off(self):
        with self.assertRaises(CommandError):
            self.run_command()
        self.assertEqual(User.objects.filter(role=User.Role.DOCTOR).count(), 0)

    @override_settings(DEBUG=False)
    def test_allow_flag_overrides_debug_guard_with_warning(self):
        output = self.run_command(password="known-test-password", allow_production_test_data=True)
        self.assertIn("WARNING", output)
        self.assertEqual(User.objects.filter(role=User.Role.DOCTOR).count(), 6)
