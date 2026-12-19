"""TOTP multi-factor authentication (RFC 6238) with encrypted secrets.

Secrets are generated with ``secrets`` and stored only as AES-GCM ciphertext
under the dedicated ``MFA_SECRET_KEY`` environment key (base64url-encoded
32 bytes, the same format as ``REPORT_ROOT_KEY`` but a different key). The
key is never derived from ``DJANGO_SECRET_KEY`` and never falls back to
plaintext: without a valid key, enrollment and TOTP verification fail
closed with :class:`MfaUnavailable`, while accounts without MFA keep
signing in normally and recovery codes (stored as salted hashes) still work
for accounts that already enrolled. Losing the key therefore means those
users sign in with a recovery code and re-enroll, or the owner resets their
MFA — it never silently weakens storage.

Secrets and recovery codes are never logged, emailed, or put in URLs.
"""

import base64
import hashlib
import hmac
import io
import os
import secrets
import struct
import time
from urllib.parse import quote

import segno
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.sessions.models import Session
from django.utils import timezone
from django.utils.safestring import mark_safe

from .models import MfaAuditEvent, MfaRecoveryCode

ISSUER = "Care Bridge"
STEP_SECONDS = 30
DIGITS = 6
RECOVERY_CODE_COUNT = 10
# Unambiguous alphabet (no 0/O, 1/I/L) for codes people may type by hand.
_RECOVERY_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class MfaUnavailable(Exception):
    """MFA cannot be used safely right now (e.g. no valid MFA_SECRET_KEY)."""


def _key():
    try:
        raw = str(settings.MFA_SECRET_KEY).encode("ascii")
        key = base64.b64decode(raw, altchars=b"-_", validate=True)
        if len(key) != 32:
            raise ValueError()
        return key
    except (AttributeError, UnicodeError, ValueError) as exc:
        raise MfaUnavailable(
            "MFA is unavailable: set MFA_SECRET_KEY to a base64url-encoded "
            "32-byte key (python scripts/setup_local.py generates one locally)."
        ) from exc


def mfa_key_configured():
    try:
        _key()
    except MfaUnavailable:
        return False
    return True


def generate_secret():
    """Return a new base32 TOTP secret (160 bits)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _aad(user):
    return f"care-bridge-mfa:{user.pk}".encode()


def encrypt_secret(user, secret):
    nonce = os.urandom(12)
    sealed = nonce + AESGCM(_key()).encrypt(nonce, secret.encode("ascii"), _aad(user))
    return base64.urlsafe_b64encode(sealed).decode("ascii")


def decrypt_secret(user, ciphertext):
    try:
        sealed = base64.b64decode(ciphertext.encode("ascii"), altchars=b"-_", validate=True)
        if len(sealed) < 29:
            raise ValueError()
        return AESGCM(_key()).decrypt(sealed[:12], sealed[12:], _aad(user)).decode("ascii")
    except MfaUnavailable:
        raise
    except Exception as exc:
        raise MfaUnavailable("The stored MFA secret cannot be read.") from exc


def provisioning_uri(user, secret):
    label = quote(f"{ISSUER}:{user.email}")
    return (
        f"otpauth://totp/{label}?secret={secret}&issuer={quote(ISSUER)}"
        f"&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}"
    )


def provisioning_qr_svg(uri):
    """Inline SVG QR code for our own otpauth provisioning URI.

    Rendered server-side with segno; the secret never leaves in a URL or
    external image request. Only URIs this module generated are accepted,
    and the returned markup is library output (paths only, no script or
    external references), so it is safe to mark as safe HTML. Black on
    white with a quiet-zone border for reliable phone scanning.
    """
    if not uri.startswith("otpauth://totp/"):
        raise ValueError("QR codes are only generated for otpauth provisioning URIs.")
    qr = segno.make(uri, error="m")
    buffer = io.BytesIO()
    qr.save(buffer, kind="svg", scale=4, border=4, dark="#000000", light="#ffffff")
    svg = buffer.getvalue().decode("utf-8")
    # Drop the XML declaration; this is inline HTML, not a document.
    svg = svg.split("\n", 1)[1] if svg.startswith("<?xml") else svg
    svg = svg.replace(
        "<svg ",
        '<svg role="img" aria-label="QR code for authenticator app setup" ',
        1,
    )
    return mark_safe(svg)  # noqa: S308 - segno-generated paths from our own URI


def grouped_secret(secret):
    return " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))


def totp_code(secret, counter):
    """RFC 4226/6238 code for one counter value."""
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10**DIGITS)).zfill(DIGITS)


def normalize_code(code):
    return "".join(str(code).split()).replace("-", "").upper()


def match_totp_counter(secret, code, *, last_counter=None, at=None):
    """Return the matched counter for a code within ±1 step, else None.

    Counters at or below ``last_counter`` are replays and never match.
    """
    code = normalize_code(code)
    if len(code) != DIGITS or not code.isdigit():
        return None
    current = int((time.time() if at is None else at) // STEP_SECONDS)
    for counter in (current, current - 1, current + 1):
        if counter < 0 or (last_counter is not None and counter <= last_counter):
            continue
        if hmac.compare_digest(totp_code(secret, counter), code):
            return counter
    return None


def verify_totp(user, code, *, ciphertext=None, last_counter="stored"):
    """Verify a TOTP code for ``user``; return the matched counter or None.

    Raises MfaUnavailable if the secret cannot be decrypted (missing or
    wrong MFA_SECRET_KEY) so callers fail closed instead of guessing.
    """
    secret = decrypt_secret(
        user, ciphertext if ciphertext is not None else user.mfa_secret_ciphertext
    )
    if last_counter == "stored":
        last_counter = user.mfa_last_counter
    return match_totp_counter(secret, code, last_counter=last_counter)


def generate_recovery_codes(user):
    """Replace the user's recovery codes; return the plaintext codes once."""
    codes = []
    rows = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(12))
        codes.append("-".join(raw[i : i + 4] for i in range(0, 12, 4)))
        rows.append(MfaRecoveryCode(user=user, code_hash=make_password(raw)))
    user.mfa_recovery_codes.all().delete()
    MfaRecoveryCode.objects.bulk_create(rows)
    return codes


def consume_recovery_code(user, code):
    """Mark a matching unused recovery code used. Caller holds the user lock."""
    normalized = normalize_code(code)
    if len(normalized) != 12:
        return False
    for row in user.mfa_recovery_codes.filter(used_at__isnull=True):
        if check_password(normalized, row.code_hash):
            row.used_at = timezone.now()
            row.save(update_fields=["used_at"])
            return True
    return False


def verify_second_factor(user, code):
    """Verify TOTP or a recovery code. Caller must hold the user row lock.

    Returns True on success (and records the TOTP counter / consumes the
    recovery code). Raises MfaUnavailable only when a TOTP-looking code
    cannot be checked because the secret is unreadable; recovery codes are
    still tried first in that case by the caller-facing order below.
    """
    normalized = normalize_code(code)
    if len(normalized) == DIGITS and normalized.isdigit():
        counter = verify_totp(user, normalized)
        if counter is None:
            return False
        user.mfa_last_counter = counter
        user.save(update_fields=["mfa_last_counter"])
        return True
    return consume_recovery_code(user, normalized)


def audit(user, actor, event):
    return MfaAuditEvent.objects.create(user=user, actor=actor, event=event)


def clear_mfa(user):
    """Remove all MFA state from a locked user row (does not save)."""
    user.mfa_secret_ciphertext = ""
    user.mfa_pending_secret_ciphertext = ""
    user.mfa_pending_created_at = None
    user.mfa_enabled_at = None
    user.mfa_last_counter = None
    user.mfa_session_version += 1


PENDING_TTL_SECONDS = 600
ENROLLMENT_TTL_SECONDS = 900


def mark_mfa_verified(request, user):
    request.session["mfa_verified"] = {
        "user": str(user.pk),
        "version": user.mfa_session_version,
    }
    request.session.pop("mfa_pending_since", None)


def session_mfa_verified(request, user):
    marker = request.session.get("mfa_verified") or {}
    return marker.get("user") == str(user.pk) and marker.get("version") == user.mfa_session_version


def delete_user_sessions(user, *, keep_session_key=None):
    """Delete stored sessions for ``user`` except optionally the current one."""
    for session in Session.objects.filter(expire_date__gt=timezone.now()):
        if keep_session_key and session.session_key == keep_session_key:
            continue
        try:
            data = session.get_decoded()
        except Exception:
            continue
        if str(data.get("_auth_user_id")) == str(user.pk):
            session.delete()
