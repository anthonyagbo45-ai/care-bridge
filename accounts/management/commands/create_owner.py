"""Create the first Care Bridge owner (superuser) account.

This is the production first-run step. It takes the owner's real name and
email, prompts for the password without echoing it, and refuses to run
once an owner account exists, so it can never be used to add a second
back-door administrator to a live deployment. Further owners are created
by an existing owner in the owner console.
"""

import getpass

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.utils import timezone

from accounts.models import User


class Command(BaseCommand):
    help = "Create the first owner account (real name and email; password is prompted)."

    def add_arguments(self, parser):
        parser.add_argument("--email", help="Owner email address (prompted if omitted).")
        parser.add_argument("--name", help="Owner full name (prompted if omitted).")

    def handle(self, *args, **options):
        if User.objects.filter(is_superuser=True).exists():
            raise CommandError(
                "An owner account already exists. Sign in as that owner, or "
                "have an existing owner create another owner in the owner console."
            )
        email = (options["email"] or input("Owner email address: ")).strip().lower()
        name = (options["name"] or input("Owner full name: ")).strip()
        if not name:
            raise CommandError("A full name is required.")
        try:
            validate_email(email)
        except ValidationError:
            raise CommandError("Enter a valid email address.") from None
        if User.objects.filter(email__iexact=email).exists():
            raise CommandError("An account with that email address already exists.")
        password = getpass.getpass("Owner password: ")
        if password != getpass.getpass("Owner password (again): "):
            raise CommandError("Passwords do not match; no account was created.")
        first_name, _, last_name = name.partition(" ")
        user = User(email=email, first_name=first_name, last_name=last_name)
        try:
            validate_password(password, user=user)
        except ValidationError as error:
            raise CommandError(" ".join(error.messages)) from None
        owner = User.objects.create_superuser(
            email,
            password,
            first_name=first_name,
            last_name=last_name,
            email_verified_at=timezone.now(),
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"Owner account created for {owner.email}. Sign in and open "
                "/owner/ to approve hospitals and verify doctors. Turn on "
                "MFA from Account security straight away."
            )
        )
