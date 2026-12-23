"""Create imaginary doctors for local / pre-production testing only.

For each approved hospital this ensures three clearly fictional doctors
exist, are verified, and are actively linked to that hospital, so cases
can be assigned to them straight away while testing. This is an operator
command for a test database: it refuses to run with DEBUG off unless the
operator explicitly passes --allow-production-test-data, and these
accounts must be deleted before any real deployment goes live.
"""

import secrets
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify

from accounts.models import Hospital, LocumLink, User

# Clearly imaginary people; the "(Test)" surname keeps them obvious in
# every doctor picker so nobody mistakes them for real clinicians.
TEST_DOCTORS = (
    ("Adaeze", "Okafor (Test)", User.Specialty.GENERAL_PRACTICE),
    ("Ibrahim", "Bello (Test)", User.Specialty.INTERNAL_MEDICINE),
    ("Funke", "Adebayo (Test)", User.Specialty.PAEDIATRICS),
)


class Command(BaseCommand):
    help = (
        "Create 3 imaginary, verified, linked doctors for each approved "
        "hospital (local/pre-production testing only)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--password",
            help=(
                "Password for newly created test doctors. If omitted, one "
                "shared random password is generated and printed once."
            ),
        )
        parser.add_argument(
            "--allow-production-test-data",
            action="store_true",
            help=(
                "Allow running even when DEBUG is off. Only for a "
                "pre-production test database — never a live deployment."
            ),
        )

    def handle(self, *args, **options):
        if not settings.DEBUG and not options["allow_production_test_data"]:
            raise CommandError(
                "Refusing to create imaginary doctors with DEBUG off. "
                "This command is for local/pre-production testing only. "
                "If this really is a test database, re-run with "
                "--allow-production-test-data."
            )
        if not settings.DEBUG:
            self.stdout.write(
                self.style.WARNING(
                    "WARNING: creating imaginary test doctors with DEBUG "
                    "off. Delete these accounts before real patients use "
                    "this deployment."
                )
            )

        hospitals = list(Hospital.objects.filter(is_approved=True).order_by("name", "id"))
        if not hospitals:
            self.stdout.write(
                self.style.WARNING(
                    "No approved hospitals yet, so no test doctors were "
                    "created. Sign in as the owner, open /owner/ -> "
                    "Hospitals, add a hospital and tick 'Is approved', "
                    "then run this command again."
                )
            )
            return

        password = options["password"] or secrets.token_urlsafe(12)
        now = timezone.now()
        created_emails = []

        with transaction.atomic():
            for hospital in hospitals:
                slug = slugify(hospital.name) or str(hospital.pk)[:8]
                inviter = (
                    User.objects.filter(role=User.Role.STAFF, hospital=hospital, is_active=True)
                    .order_by("email")
                    .first()
                    or User.objects.filter(is_superuser=True, is_active=True)
                    .order_by("email")
                    .first()
                )
                if inviter is None:
                    raise CommandError(
                        f"No hospital team member or owner account exists to "
                        f"link test doctors to {hospital.name}. Create the "
                        f"owner first (python manage.py create_owner)."
                    )
                for index, (first_name, last_name, specialty) in enumerate(TEST_DOCTORS, start=1):
                    email = f"test.doctor{index}.{slug}@carebridge.test"
                    doctor = User.objects.filter(email__iexact=email).first()
                    if doctor is None:
                        doctor = User.objects.create_user(
                            email=email,
                            password=password,
                            first_name=first_name,
                            last_name=last_name,
                            role=User.Role.DOCTOR,
                            email_verified_at=now,
                            registration_number=f"TEST-MDCN-{index:03d}",
                            doctor_verified=True,
                            verification_reference="Imaginary test doctor",
                            doctor_verified_at=now,
                            doctor_verification_expires_at=now + timedelta(days=365),
                            specialty=specialty,
                        )
                        created_emails.append(email)
                    link, _ = LocumLink.objects.get_or_create(
                        hospital=hospital,
                        doctor=doctor,
                        defaults={
                            "invited_by": inviter,
                            "state": LocumLink.State.ACTIVE,
                            "accepted_at": now,
                        },
                    )
                    if link.state != LocumLink.State.ACTIVE or link.accepted_at is None:
                        link.state = LocumLink.State.ACTIVE
                        link.accepted_at = link.accepted_at or now
                        link.save(update_fields=["state", "accepted_at"])
                self.stdout.write(
                    f"{hospital.name}: 3 test doctors ready "
                    f"(test.doctor1.{slug}@carebridge.test, "
                    f"test.doctor2.{slug}@carebridge.test, "
                    f"test.doctor3.{slug}@carebridge.test)"
                )

        if created_emails:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Created {len(created_emails)} test doctor(s). "
                    f"Shared password for the new accounts: {password}"
                )
            )
            self.stdout.write(
                "Sign in with any test doctor email above and that "
                "password to accept/respond to cases. Delete these "
                "accounts before go-live."
            )
        else:
            self.stdout.write(
                "All test doctors already existed; links checked and "
                "activated. Existing passwords were left unchanged."
            )
