# MFA — implemented

Multi-factor authentication was implemented on 19 December 2026 on branch
`feature/care-bridge-missing-features` (local, not yet pushed), following
the design that previously lived in this file. This note records the
implemented behaviour and the decisions that remain for the deployment
owner. User-facing instructions are in the README's MFA section.

## Implemented behaviour

- TOTP (RFC 6238, SHA-1, 30-second step, 6 digits) using only the standard
  library (`hmac`/`hashlib`/`secrets`). Any standard authenticator app
  works: enrollment shows a QR code (inline SVG generated server-side with
  segno, encoding the `otpauth://` provisioning URI, issuer "Care Bridge",
  account = user email) plus the secret key for manual setup-key entry as
  a no-camera fallback. The QR code, secret and URI are shown only in that
  private, no-store enrollment response — never in a URL or external
  image request.
- Per-user 160-bit secret, stored only as AES-GCM ciphertext (existing
  `cryptography` dependency) under the dedicated `MFA_SECRET_KEY`
  environment key (base64url-encoded 32 bytes), never the report key and
  never derived from `DJANGO_SECRET_KEY`. Secrets are never logged,
  emailed, put in URLs, or shown again after enrollment. Without a valid
  key, enrollment and authenticator-code verification fail closed with a
  clear message, accounts without MFA sign in normally, and recovery codes
  still work for enrolled accounts. `scripts/setup_local.py` generates the
  key locally and appends one to an existing `.env` that lacks it.
- **Key backup/rotation warning:** back up `MFA_SECRET_KEY` securely with
  the rest of the configuration. Losing or changing it makes stored
  secrets unreadable; affected users sign in with a recovery code and
  re-enroll, or the owner resets their MFA. There is no in-app key
  rotation yet.
- Enrollment only from an authenticated session after password
  re-confirmation; a valid code is required before MFA turns on, and the
  enrollment code itself can never be replayed. Ten single-use recovery
  codes are then shown once and stored only as salted hashes.
- Two-step sign-in: password first, then a pending-MFA session (10-minute
  expiry) that middleware keeps away from every app view — cases, reports,
  video, links, account pages and the owner console — until a TOTP or
  recovery code succeeds. Only the challenge, sign-out and static assets
  are reachable while pending. This also covers the owner-admin login
  path. Challenge attempts are throttled like sign-in; codes are accepted
  for at most one time step of drift and each code is single-use (last
  accepted counter recorded). Session keys are cycled on sign-in, MFA
  completion, enrollment and disable.
- Password reset does not bypass MFA: after a reset, the next sign-in
  still requires the second factor.
- Disabling MFA or regenerating recovery codes requires password plus a
  current TOTP or recovery code. Disabling deletes recovery codes and
  signs out the user's other sessions. The owner can reset a locked-out
  user's MFA from the owner console (not their own); the reset is recorded
  in the MFA audit trail and the admin log, and signs out that user's
  sessions.
- Policy: optional enrollment for all roles by default, so existing
  accounts are not locked out. `MFA_REQUIRED=1` forces every
  account without MFA to enroll before using the app (enrollment, sign-out
  and static assets remain reachable) and refuses to start without a valid
  `MFA_SECRET_KEY`. Recommended rollout: a grace period with the flag off
  while users enroll, check the owner console's "MFA on" column, then turn
  the flag on.

## Tests

`accounts/test_mfa.py` (16 tests) covers enrollment password/code
requirements, secret encryption at rest, wrong/expired/replayed codes,
±1-step drift, recovery-code single use and hashing, challenge throttling,
pending-session isolation (including `/owner/`), password-reset
interaction, disable session invalidation, owner-reset audit and
re-enrollment, the `MFA_REQUIRED` policy, missing-key fail-closed
behaviour, superuser enrollment/owner-login challenge, owner bootstrap
via `create_owner`, and sign-in without MFA when not required. Full suite: 133 tests passing locally (see
`docs/VERIFICATION.md`). No real authenticator device or live deployment
has been tested.

## Remaining decisions for the deployment owner

- Whether and when MFA becomes mandatory (`MFA_REQUIRED=1`) for doctors,
  hospital staff and the owner account, and the grace-period length.
- How shared ward devices are handled: each named user needs their own
  authenticator or recovery codes; there is no shared-device exemption.
- `MFA_SECRET_KEY` backup custody and a future rotation procedure.
