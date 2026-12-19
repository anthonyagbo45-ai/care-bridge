"""Case inbox search and filters; fictional records only.

The search term is a patient identifier: these tests pin down that it only
ever travels in a POST body and the server-side session, never in a URL.
"""

import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Hospital, LocumLink, User

from .models import Case

LAGOS = ZoneInfo("Africa/Lagos")


class SearchFilterFixture(TestCase):
    password = "Fictional-test-passphrase-704!"

    def setUp(self):
        cache.clear()
        self.hospital = Hospital.objects.create(name="Fictional Cedar", is_approved=True)
        self.other_hospital = Hospital.objects.create(name="Fictional Elm", is_approved=True)
        self.staff = self._user("cedar@example.test", User.Role.STAFF, self.hospital)
        self.other_staff = self._user("elm@example.test", User.Role.STAFF, self.other_hospital)
        self.doctor = self._user("doctor@example.test", User.Role.DOCTOR, verified=True)
        self.other_doctor = self._user("other-doctor@example.test", User.Role.DOCTOR, verified=True)
        for hospital, staff, doctor in (
            (self.hospital, self.staff, self.doctor),
            (self.hospital, self.staff, self.other_doctor),
            (self.other_hospital, self.other_staff, self.doctor),
        ):
            LocumLink.objects.create(
                hospital=hospital,
                doctor=doctor,
                invited_by=staff,
                state=LocumLink.State.ACTIVE,
                accepted_at=timezone.now(),
            )

    def tearDown(self):
        cache.clear()
        super().tearDown()

    def _user(self, email, role, hospital=None, verified=False):
        return User.objects.create_user(
            email=email,
            password=self.password,
            role=role,
            hospital=hospital,
            email_verified_at=timezone.now(),
            doctor_verified=verified,
        )

    def make_case(self, name="Fictional Adult", reference="SYNTHETIC-42", **overrides):
        values = {
            "hospital": self.hospital,
            "created_by": self.staff,
            "doctor": self.doctor,
            "patient_name": name,
            "patient_reference": reference,
            "age_years": 42,
            "presenting_complaint": "Fictional complaint.",
            "status": Case.Status.PENDING,
            "review_mode": Case.ReviewMode.TEXT,
            "consent_method": Case.ConsentMethod.VERBAL,
            "consent_party": Case.ConsentParty.PATIENT,
            "consent_at": timezone.now(),
        }
        values.update(overrides)
        return Case.objects.create(**values)

    def search(self, term, **filters):
        return self.client.post(
            reverse("care:case-search"), {"q": term, "action": "apply", **filters}
        )

    def inbox(self, **params):
        return self.client.get(reverse("care:case-list"), params)

    def names(self, response):
        return [case.patient_name for case in response.context["cases"]]


class SearchTests(SearchFilterFixture):
    def test_search_by_name_and_reference_partial_case_insensitive(self):
        self.make_case(name="Adaeze Fictional", reference="REF-100")
        self.make_case(name="Bola Fictional", reference="REF-200")
        self.client.force_login(self.staff)

        response = self.search("adaeze")
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("adaeze", response["Location"].lower())
        self.assertEqual(self.names(self.inbox()), ["Adaeze Fictional"])

        self.search("ref-20")
        self.assertEqual(self.names(self.inbox()), ["Bola Fictional"])

    def test_search_term_absent_from_pagination_links(self):
        for index in range(25):
            self.make_case(name=f"Searchable Patient {index:02d}", reference=f"S-{index}")
        self.client.force_login(self.staff)
        self.search("Searchable")
        response = self.inbox()
        self.assertContains(response, "page=2")
        self.assertNotContains(response, "page=2&amp;q=")
        self.assertNotIn("q=Searchable", response.content.decode())
        page_two = self.inbox(page=2)
        self.assertEqual(len(self.names(page_two)), 5)

    def test_clear_search_and_clear_all(self):
        self.make_case(name="Adaeze Fictional")
        self.make_case(name="Bola Fictional")
        self.client.force_login(self.staff)
        self.search("Adaeze")
        self.assertEqual(len(self.names(self.inbox())), 1)

        response = self.client.post(
            reverse("care:case-search"), {"action": "clear_search", "status": "PENDING"}
        )
        self.assertIn("status=PENDING", response["Location"])
        self.assertEqual(len(self.names(self.inbox(status="PENDING"))), 2)

        self.search("Adaeze")
        response = self.client.post(reverse("care:case-search"), {"action": "clear_all"})
        self.assertEqual(response["Location"], reverse("care:case-list"))
        self.assertEqual(len(self.names(self.inbox())), 2)

    def test_empty_search_clears_and_long_query_is_capped(self):
        self.make_case()
        self.client.force_login(self.staff)
        self.search("Fictional")
        self.search("   ")
        self.assertNotIn("case_search_query", self.client.session)
        self.search("x" * 500)
        self.assertEqual(len(self.client.session["case_search_query"]), 100)

    def test_cross_hospital_and_other_doctor_isolation(self):
        self.make_case(
            name="Elm Patient",
            hospital=self.other_hospital,
            created_by=self.other_staff,
            doctor=self.other_doctor,
        )
        self.make_case(name="Cedar Patient", doctor=self.other_doctor)
        self.client.force_login(self.staff)
        self.search("Elm Patient")
        self.assertEqual(self.names(self.inbox()), [])

        self.client.force_login(self.doctor)
        self.search("Cedar Patient")
        self.assertEqual(self.names(self.inbox()), [])

    def test_doctor_cannot_find_withdrawn_or_revoked_cases(self):
        withdrawn = self.make_case(name="Withdrawn Patient")
        Case.objects.filter(pk=withdrawn.pk).update(consent_withdrawn_at=timezone.now())
        revoked_case = self.make_case(
            name="Revoked Patient",
            hospital=self.other_hospital,
            created_by=self.other_staff,
        )
        LocumLink.objects.filter(hospital=self.other_hospital, doctor=self.doctor).update(
            state=LocumLink.State.REVOKED
        )
        self.client.force_login(self.doctor)
        self.search("Patient")
        self.assertEqual(self.names(self.inbox()), [])
        self.assertTrue(Case.objects.filter(pk=revoked_case.pk).exists())


class FilterTests(SearchFilterFixture):
    def test_status_mode_and_attention_filters(self):
        self.make_case(name="Pending Written", status=Case.Status.PENDING)
        self.make_case(
            name="Reviewing Video",
            status=Case.Status.IN_REVIEW,
            review_mode=Case.ReviewMode.VIDEO,
        )
        self.make_case(name="Responded Written", status=Case.Status.RESPONDED)
        self.client.force_login(self.staff)
        self.assertEqual(self.names(self.inbox(status="IN_REVIEW")), ["Reviewing Video"])
        self.assertEqual(self.names(self.inbox(mode="VIDEO")), ["Reviewing Video"])
        # Hospital attention = consultation ready (incl. corrections).
        self.assertEqual(self.names(self.inbox(view="attention")), ["Responded Written"])

        self.client.force_login(self.doctor)
        self.assertEqual(
            sorted(self.names(self.inbox(view="attention"))),
            ["Pending Written", "Reviewing Video"],
        )

    def test_person_filter_choices_are_scoped(self):
        self.make_case(name="Mine", doctor=self.doctor)
        self.make_case(name="Colleague Case", doctor=self.other_doctor)
        self.make_case(
            name="Elm Case",
            hospital=self.other_hospital,
            created_by=self.other_staff,
            doctor=self.doctor,
        )
        self.client.force_login(self.staff)
        response = self.inbox(doctor=str(self.other_doctor.pk))
        self.assertEqual(self.names(response), ["Colleague Case"])
        choice_ids = {str(choice.pk) for choice in response.context["person_choices"]}
        self.assertEqual(choice_ids, {str(self.doctor.pk), str(self.other_doctor.pk)})

        self.client.force_login(self.doctor)
        response = self.inbox(hospital=str(self.other_hospital.pk))
        self.assertEqual(self.names(response), ["Elm Case"])
        choice_ids = {str(choice.pk) for choice in response.context["person_choices"]}
        self.assertEqual(choice_ids, {str(self.hospital.pk), str(self.other_hospital.pk)})

    def test_person_filter_outside_scope_is_ignored_with_message(self):
        self.make_case(name="Mine")
        outsider = self._user("outsider@example.test", User.Role.DOCTOR, verified=True)
        self.client.force_login(self.staff)
        response = self.inbox(doctor=str(outsider.pk))
        self.assertEqual(self.names(response), ["Mine"])
        self.assertContains(response, "not available")

    def test_date_range_uses_lagos_calendar_days(self):
        # 23:30 Lagos on 1 Dec is still 1 Dec locally (22:30 UTC).
        late = self.make_case(name="Late December")
        Case.objects.filter(pk=late.pk).update(
            created_at=datetime(2026, 12, 1, 23, 30, tzinfo=LAGOS)
        )
        early = self.make_case(name="Early December")
        Case.objects.filter(pk=early.pk).update(
            created_at=datetime(2026, 12, 2, 0, 30, tzinfo=LAGOS)
        )
        self.client.force_login(self.staff)
        self.assertEqual(
            self.names(self.inbox(**{"from": "2026-12-01", "to": "2026-12-01"})),
            ["Late December"],
        )
        self.assertEqual(
            self.names(self.inbox(**{"from": "2026-12-02"})),
            ["Early December"],
        )

    def test_invalid_filters_never_500_or_leak(self):
        self.make_case(name="Mine")
        self.client.force_login(self.staff)
        response = self.inbox(
            status="NOPE",
            mode="PIGEON",
            view="everything",
            doctor="not-a-uuid",
            sort="random",
            **{"from": "2026-13-40", "to": "yesterday"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.names(response), ["Mine"])
        self.assertContains(response, "not valid")

        response = self.inbox(**{"from": "2026-12-10", "to": "2026-12-01"})
        self.assertEqual(self.names(response), ["Mine"])
        self.assertContains(response, "after the end date")

    def test_combined_search_and_filters_with_pagination(self):
        for index in range(25):
            self.make_case(
                name=f"Combined Patient {index:02d}",
                status=Case.Status.IN_REVIEW,
                review_mode=Case.ReviewMode.VIDEO,
            )
        self.make_case(name="Combined Other", status=Case.Status.PENDING)
        self.client.force_login(self.staff)
        self.search("Combined Patient")
        response = self.inbox(status="IN_REVIEW", mode="VIDEO")
        self.assertEqual(response.context["page_obj"].paginator.count, 25)
        self.assertContains(response, "status=IN_REVIEW")
        self.assertContains(response, "mode=VIDEO")
        page_two = self.inbox(status="IN_REVIEW", mode="VIDEO", page=2)
        self.assertEqual(len(self.names(page_two)), 5)

    def test_sorting_orders(self):
        base = timezone.now() - timedelta(days=3)
        cases = []
        for index, name in enumerate(("First", "Second", "Third")):
            case = self.make_case(name=name)
            Case.objects.filter(pk=case.pk).update(
                created_at=base + timedelta(days=index),
                updated_at=base + timedelta(days=2 - index),
            )
            cases.append(case)
        self.client.force_login(self.staff)
        self.assertEqual(self.names(self.inbox()), ["Third", "Second", "First"])
        self.assertEqual(self.names(self.inbox(sort="oldest")), ["First", "Second", "Third"])
        self.assertEqual(self.names(self.inbox(sort="updated")), ["First", "Second", "Third"])

    def test_result_count_and_empty_states(self):
        self.client.force_login(self.staff)
        response = self.inbox()
        self.assertContains(response, "Your first handover starts here")

        self.make_case(name="Only Case")
        self.search("no such patient")
        response = self.inbox()
        self.assertContains(response, "No cases match your search or filters")
        self.assertContains(response, "0 of 1 cases shown")

    def test_pending_mfa_user_is_blocked_from_search_and_list(self):
        self.make_case(name="Secret Patient")
        User.objects.filter(pk=self.doctor.pk).update(
            mfa_enabled_at=timezone.now(), mfa_secret_ciphertext="ciphertext"
        )
        self.client.force_login(self.doctor)
        session = self.client.session
        session["mfa_pending_since"] = int(time.time())
        session.save()
        response = self.inbox()
        self.assertEqual(response.status_code, 302)
        self.assertIn("mfa", response["Location"])
        response = self.search("Secret")
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("Secret", response["Location"])

    def test_inbox_updates_marker_unchanged_by_filters(self):
        self.make_case(name="One")
        self.client.force_login(self.staff)
        self.search("One")
        filtered = self.inbox(status="PENDING")
        updates = self.client.get(reverse("care:inbox-updates"))
        self.assertEqual(updates.status_code, 200)
        self.assertEqual(updates.json()["revision"], filtered.context["updates_revision"])
