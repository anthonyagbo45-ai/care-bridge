"""Signed email proofs that expire and change with the account credentials.

Activation and password-reset proofs use different salts, so a link issued
for one purpose can never be replayed for the other. Both digests bind the
account id, email, password hash and ``email_token_version``; changing the
password or bumping the version therefore consumes every outstanding link.
"""

from django.core import signing
from django.utils.crypto import constant_time_compare, salted_hmac

SALT = "locumbridge.email-activation.v1"
MAX_AGE = 24 * 60 * 60
RESET_SALT = "locumbridge.password-reset.v1"
RESET_MAX_AGE = 60 * 60


def _digest(user, salt):
    value = f"{user.pk}|{user.email}|{user.password}|{user.email_token_version}"
    return salted_hmac(salt, value, algorithm="sha256").hexdigest()


def _valid(user, token, salt, max_age):
    try:
        payload = signing.loads(token, salt=salt, max_age=max_age)
        return constant_time_compare(payload.get("proof", ""), _digest(user, salt))
    except (signing.BadSignature, TypeError, AttributeError):
        return False


def activation_token(user):
    return signing.dumps({"proof": _digest(user, SALT)}, salt=SALT)


def valid_activation_token(user, token):
    return _valid(user, token, SALT, MAX_AGE)


def password_reset_token(user):
    return signing.dumps({"proof": _digest(user, RESET_SALT)}, salt=RESET_SALT)


def valid_password_reset_token(user, token):
    return _valid(user, token, RESET_SALT, RESET_MAX_AGE)
