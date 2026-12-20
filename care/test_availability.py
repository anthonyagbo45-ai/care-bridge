import time
from datetime import datetime, timedelta
from datetime import time as dt_time
from zoneinfo import ZoneInfo

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.availability import BUSY, NOT_SET, OFF_DUTY, ON_CALL, effective_availability
from accounts.models import DoctorAvailability, Hospital, LocumLink, OnCallWindow, User

from .forms import CaseForm
from .models import Case, NotificationOutbox
from .services import create_case

LAGOS = ZoneInfo("Africa/Lagos")


def lagos(year, month, day, hour=0, minute=0):
    return timezone.make_aware(datetime(year, month, day, hour, minute), LAGOS)


class AvailabilityTests(TestCase):
    password = "Fictional-Availability-Password-42!"

    @classmethod
    def setUpTestData(cls):
        cls.hospital = Hospital.objects.create(name="Fictional Cedar Hospital", is_approved=True)
        cls.other_hospital = Hospital.objects.create(
            name="Fictional Elm Hospital", is_approved=True
        )
        cls.staff = User.objects.create_user(
            email="cedar@example.test",
            password=cls.password,
            first_name="Cedar Team",
            role=User.Role.STAFF,
            hospital=cls.hospital,
            email_verified_at=timezone.now(),
        )
        cls.other_staff = User.objects.create_user(
            email="elm@example.test",
            password=cls.password,
            role=User.Role.STAFF,
            hospital=cls.other_hospital,
            email_verified_at=timezone.now(),
        )
        cls.doctor = User.objects.create_user(
            email="doctor@example.test",
            password=cls.password,
            first_name="Fictional Doctor",
            role=User.Role.DOCTOR,
            email_verified_at=timezone.now(),
            doctor_verified=True,
            registration_number="FICTIONAL-001",
        )
        LocumLink.objects.create(
            hospital=cls.hospital,
            doctor=cls.doctor,
            invited_by=cls.staff,
            state=LocumLink.State.ACTIVE,
            accepted_at=timezone.now(),
        )

    def set_manual(self, status, until=None, note=""):
        return DoctorAvailability.objects.update_or_create(
            doctor=self.doctor,
            defaults={"status": status, "status_until": until, "note": note},
        )[0]

    def add_window(self, weekday, start, end):
        return OnCallWindow.objects.create(
            doctor=self.doctor, weekday=weekday, start_time=start, end_time=end
        )

    def case_data(self, **overrides):
        data = {
            "doctor": self.doctor,
            "patient_name": "Fictional Adult",
            "patient_reference": "SYNTHETIC-42",
            "age_years": 42,
            "presenting_complaint": "Fictional non-emergency review request.",
            "history": "",
            "allergies": "",
            "medications": "",
            "review_mode": Case.ReviewMode.TEXT,
            "consent_method": Case.ConsentMethod.VERBAL,
            "consent_party": Case.ConsentParty.PATIENT,
            "consent_confirmed": True,
            "video_consent": False,
        }
        data.update(overrides)
        return data

    # --- Effective-status resolution -------------------------------------

    def test_not_set_when_doctor_has_set_nothing(self):
        effective = effective_availability(self.doctor, lagos(2026, 12, 21, 10))
        self.assertEqual(effective.status, NOT_SET)
        self.assertEqual(effective.label, "Availability not set")

    def test_manual_status_wins_over_on_call_window(self):
        self.add_window(0, dt_time(9), dt_time(17))  # Monday
        self.set_manual(BUSY, until=lagos(2026, 12, 21, 14), note="in theatre")
        effective = effective_availability(self.doctor, lagos(2026, 12, 21, 10))
        self.assertEqual(effective.status, BUSY)
        self.assertEqual(effective.label, "Busy until 14:00")
        self.assertEqual(effective.note, "in theatre")

    def test_expired_manual_status_falls_back_to_window(self):
        self.add_window(0, dt_time(9), dt_time(17))
        self.set_manual(BUSY, until=lagos(2026, 12, 21, 9, 30), note="stale note")
        effective = effective_availability(self.doctor, lagos(2026, 12, 21, 10))
        self.assertEqual(effective.status, ON_CALL)
        self.assertEqual(effective.label, "On call until 17:00")
        self.assertEqual(effective.note, "")

    def test_overnight_window_crosses_midnight(self):
        self.add_window(4, dt_time(19), dt_time(7))  # Friday 19:00 - Saturday 07:00
        friday_night = effective_availability(self.doctor, lagos(2026, 12, 25, 23))
        self.assertEqual(friday_night.status, ON_CALL)
        self.assertEqual(friday_night.label, "On call until 07:00 tomorrow")
        saturday_early = effective_availability(self.doctor, lagos(2026, 12, 26, 2))
        self.assertEqual(saturday_early.status, ON_CALL)
        self.assertEqual(saturday_early.label, "On call until 07:00")
        saturday_morning = effective_availability(self.doctor, lagos(2026, 12, 26, 8))
        self.assertEqual(saturday_morning.status, OFF_DUTY)
        self.assertIn("on call Fri 19:00", saturday_morning.label)

    def test_windows_but_outside_them_is_off_duty(self):
        self.add_window(0, dt_time(9), dt_time(17))
        effective = effective_availability(self.doctor, lagos(2026, 12, 21, 18))
        self.assertEqual(effective.status, OFF_DUTY)
        self.assertEqual(effective.source, "schedule")

    def test_windows_evaluated_in_lagos_time(self):
        self.add_window(0, dt_time(0), dt_time(1))  # Monday 00:00-01:00 Lagos
        # Sunday 23:30 UTC is Monday 00:30 in Lagos.
        now_utc = timezone.make_aware(datetime(2026, 12, 20, 23, 30), ZoneInfo("UTC"))
        effective = effective_availability(self.doctor, now_utc)
        self.assertEqual(effective.status, ON_CALL)

    # --- Doctor UI --------------------------------------------------------

    def test_availability_page_is_doctor_only(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("accounts:availability")).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse("accounts:availability-update"),
                {"status": "BUSY", "duration": "none"},
            ).status_code,
            403,
        )
        self.client.force_login(self.doctor)
        response = self.client.get(reverse("accounts:availability"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Availability not set")
        self.assertContains(response, "Never put patient details")

    def test_doctor_sets_and_clears_manual_status(self):
        self.client.force_login(self.doctor)
        response = self.client.post(
            reverse("accounts:availability-update"),
            {"status": "BUSY", "duration": "1h", "note": "in theatre"},
        )
        self.assertEqual(response.status_code, 302)
        manual = DoctorAvailability.objects.get(doctor=self.doctor)
        self.assertEqual(manual.status, BUSY)
        self.assertEqual(manual.note, "in theatre")
        self.assertGreater(manual.status_until, timezone.now())
        self.assertLess(manual.status_until, timezone.now() + timedelta(hours=1, minutes=1))

        response = self.client.post(
            reverse("accounts:availability-update"),
            {"status": "CLEAR", "duration": "none"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(DoctorAvailability.objects.filter(doctor=self.doctor).exists())

    def test_window_add_validation_and_delete_own_only(self):
        self.client.force_login(self.doctor)
        add = reverse("accounts:on-call-window-add")
        response = self.client.post(
            add, {"weekday": "4", "start_time": "19:00", "end_time": "07:00"}
        )
        self.assertEqual(response.status_code, 302)
        window = OnCallWindow.objects.get(doctor=self.doctor)
        self.assertTrue(window.crosses_midnight)

        duplicate = self.client.post(
            add, {"weekday": "4", "start_time": "19:00", "end_time": "07:00"}
        )
        self.assertEqual(duplicate.status_code, 400)
        self.assertContains(duplicate, "already have that exact", status_code=400)

        empty = self.client.post(add, {"weekday": "1", "start_time": "09:00", "end_time": "09:00"})
        self.assertEqual(empty.status_code, 400)

        other = User.objects.create_user(
            email="other@example.test",
            password=self.password,
            role=User.Role.DOCTOR,
            email_verified_at=timezone.now(),
            doctor_verified=True,
        )
        self.client.force_login(other)
        denied = self.client.post(reverse("accounts:on-call-window-delete", args=[window.pk]))
        self.assertEqual(denied.status_code, 403)
        self.assertTrue(OnCallWindow.objects.filter(pk=window.pk).exists())

        self.client.force_login(self.doctor)
        deleted = self.client.post(reverse("accounts:on-call-window-delete", args=[window.pk]))
        self.assertEqual(deleted.status_code, 302)
        self.assertFalse(OnCallWindow.objects.filter(pk=window.pk).exists())

    def test_pending_mfa_doctor_blocked_from_availability(self):
        User.objects.filter(pk=self.doctor.pk).update(
            mfa_enabled_at=timezone.now(), mfa_secret_ciphertext="ciphertext"
        )
        self.client.force_login(self.doctor)
        session = self.client.session
        session["mfa_pending_since"] = int(time.time())
        session.save()
        response = self.client.get(reverse("accounts:availability"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("mfa", response["Location"])

    # --- Hospital visibility ---------------------------------------------

    def test_only_actively_linked_hospital_sees_availability(self):
        self.set_manual(BUSY, note="in theatre")
        self.client.force_login(self.staff)
        response = self.client.get(reverse("accounts:links"))
        self.assertContains(response, "Busy")
        self.assertContains(response, "in theatre")

        # A pending (not yet accepted) link reveals nothing.
        LocumLink.objects.create(
            hospital=self.other_hospital,
            doctor=self.doctor,
            invited_by=self.other_staff,
            state=LocumLink.State.PENDING,
        )
        self.client.force_login(self.other_staff)
        response = self.client.get(reverse("accounts:links"))
        self.assertNotContains(response, "in theatre")
        self.assertNotContains(response, "availability-busy")

    def test_doctor_picker_label_shows_status(self):
        self.set_manual(DoctorAvailability.Status.AVAILABLE)
        form = CaseForm(user=self.staff)
        labels = [label for _value, label in form.fields["doctor"].choices if label]
        self.assertTrue(any("Fictional Doctor" in label for label in labels))
        self.assertTrue(any(label.endswith("— Available") for label in labels))
        self.assertEqual(form.doctor_availability[str(self.doctor.pk)]["status"], "AVAILABLE")

    # --- Sending safeguards ----------------------------------------------

    def test_off_duty_requires_acknowledgement_and_records_it(self):
        self.set_manual(OFF_DUTY)
        with self.assertRaises(ValidationError):
            create_case(self.staff.pk, self.case_data())
        self.assertFalse(Case.objects.exists())

        case = create_case(self.staff.pk, self.case_data(off_duty_acknowledged=True))
        self.assertEqual(case.doctor_availability_at_send, OFF_DUTY)
        self.assertIsNotNone(case.off_duty_acknowledged_at)
        # Notification is still queued: off duty is never a hard block.
        self.assertTrue(
            NotificationOutbox.objects.filter(
                case=case, kind=NotificationOutbox.Kind.NEW_CASE
            ).exists()
        )

    def test_busy_and_not_set_need_no_acknowledgement(self):
        case = create_case(self.staff.pk, self.case_data())
        self.assertEqual(case.doctor_availability_at_send, NOT_SET)
        self.assertIsNone(case.off_duty_acknowledged_at)

        self.set_manual(BUSY)
        case = create_case(self.staff.pk, self.case_data())
        self.assertEqual(case.doctor_availability_at_send, BUSY)
        self.assertIsNone(case.off_duty_acknowledged_at)

    def test_status_change_between_load_and_submit_is_rechecked(self):
        self.set_manual(DoctorAvailability.Status.AVAILABLE)
        self.client.force_login(self.staff)
        response = self.client.get(reverse("care:case-create"))
        self.assertContains(response, "— Available")

        self.set_manual(OFF_DUTY)
        post_data = {
            "doctor": str(self.doctor.pk),
            "patient_name": "Fictional Adult",
            "age_years": "42",
            "presenting_complaint": "Fictional review request.",
            "review_mode": Case.ReviewMode.TEXT,
            "consent_method": Case.ConsentMethod.VERBAL,
            "consent_party": Case.ConsentParty.PATIENT,
            "consent_confirmed": "on",
        }
        response = self.client.post(reverse("care:case-create"), post_data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "off duty")
        self.assertFalse(Case.objects.exists())

        response = self.client.post(
            reverse("care:case-create"), {**post_data, "off_duty_acknowledged": "on"}
        )
        self.assertEqual(response.status_code, 302)
        case = Case.objects.get()
        self.assertEqual(case.doctor_availability_at_send, OFF_DUTY)
        self.assertIsNotNone(case.off_duty_acknowledged_at)

    def test_case_detail_and_inbox_show_availability(self):
        self.set_manual(OFF_DUTY, note="on leave")
        case = create_case(self.staff.pk, self.case_data(off_duty_acknowledged=True))
        self.client.force_login(self.staff)
        detail = self.client.get(reverse("care:case-detail", args=[case.pk]))
        self.assertContains(detail, "Off duty")
        self.assertContains(detail, "on leave")
        self.assertContains(detail, "Doctor availability when sent")
        self.assertContains(detail, "Off-duty acknowledgement recorded")

        inbox = self.client.get(reverse("care:case-list"))
        self.assertContains(inbox, "availability-off-duty")
        # The duplicated inbox block from PR #4 must not return.
        self.assertEqual(inbox.content.decode().count('id="filter-mode"'), 1)
