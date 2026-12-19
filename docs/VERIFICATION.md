# Care Bridge verification — 15 November 2026

This is an independent development MVP for fictional demonstrations, built in
the `care-bridge` repository. It does not import MEDBRIDGE application modules.
The earlier MEDBRIDGE checkout remained clean at `dbd6d06`.

## Observed checks

- Installed `requirements-dev.txt` in Care Bridge's own fresh `.venv`, without
  system package installation or Docker. Dependency consistency passed.
- All **92 tests passed in 2.715 seconds**, with no skips, using
  `DJANGO_SETTINGS_MODULE=config.test_settings`. This forces memory SQLite,
  generated test keys, a temporary private report directory and local email.
  It never opens the configured application database.
- Django system checks, migration consistency, Ruff lint and formatting passed.
- A redacted Gitleaks scan of staged source files passed. Private configuration,
  virtual environments, databases and report directories are excluded from Git.
- The final headless Chromium proof passed **57 masked screenshots at
  1440, 390 and 320 pixels**, without horizontal overflow. It uses actual
  password/CSRF forms: hospital creates a case, uploads a quarantined PNG,
  doctor accepts, validation rejects a wrong confirmation password, doctor
  finalizes the response, hospital reads and acknowledges it. Replaying the
  response POST is refused. Another hospital and a revoked doctor are denied.
  A second video-request case shows the honest unconfigured state.
- Browser proof files, credentials, database, private keys and server are removed
  after the test. Only masked screenshots remain. Clinical text and passwords
  were absent from browser request URLs and server logs; browser traffic stayed
  on the local test origin. Phone and desktop layouts were visually inspected.

## Security and correctness coverage

Tests cover account/role injection, email ownership and single-use activation,
resend failure handling, hospital and doctor approval, accepted locum links,
current authorization, cross-hospital isolation, private response headers, CSRF,
normal/owner login and consultation-confirmation throttling, case transitions,
one final response, explicit consent and vital-sign validation.

Report tests use real isolated image/PDF format parsing and authenticated
encryption, including malformed/active PDFs, size limits, tampered private bytes
and current download/preview authorization. Antivirus success is a controlled
test double. No document is declared clean by the browser proof.

Media tests use the real LiveKit JWT implementation to inspect short-lived
participant grants; provider operations are controlled test doubles. Tests cover
authorization/consent, expired calls, revocation, end-for-both cleanup retries,
cleanup blocking final response, and unconfigured or malformed optional settings.
No actual two-device media connection was made.

Independent review identified two bounded-worker starvation problems and an
unthrottled owner login; these were corrected and regression-tested. Healthy
active calls cannot consume the cleanup batch. Failed report/call attempts
rotate behind unattempted work. Stale scan outcomes cannot release a changed
report. The owner entry now uses the authentication attempt limit too.

The initial browser attempt exposed `Referrer-Policy: no-referrer` producing a
null form origin. It was corrected to `same-origin`; CSRF checking remains enabled
and a null origin is explicitly rejected in regression tests.

## Open-page updates and naming

The visible application name is **Care Bridge**, including the owner console,
email confirmation and browser titles. Existing demo addresses, environment
variables and repository identifiers remain compatible.

Sixteen new regression tests cover opaque, private inbox/case revisions, current
scope checks, read-only polling, report and video state changes, activation of
GET-only endpoints, anonymous JSON checks and safe refresh URLs after validation
errors. Read-audit events and retry timestamps do not create false updates.
Ordered report/call metadata detects changes without sending clinical content.
Two concurrent-display regressions ensure a change arriving while a page is
being rendered cannot be silently absorbed into the page's baseline marker.

The browser proof additionally verifies new-case, acceptance and final-response
alerts; report-upload alerts while a doctor types; dismissing refresh preserves
the draft; and confirmation still appears for prefilled responses after a failed
password check. It exercises the real 15-second JavaScript timer with Playwright's
clock. Controlled HTTP 503 responses verify retry delays of 30 then 60 seconds
and recovery. Simulated visibility events verify hidden-page pauses. A real
permission revocation returns 403 and stops further checks. The phone alert
layout was visually inspected. No page is replaced automatically.

No dependency or database migration is required for this update. These checks
establish open-page alerts only; no background push, actual antivirus outcome,
live media connection or guaranteed doctor response is claimed.

## Remaining deployment checks

Actual GitHub Actions results are not established by local checks. A workflow
has been added for unit/system/migration/style checks.

Actual PostgreSQL concurrency, a live ClamAV engine/current definitions,
SMTP delivery, real LiveKit room policy, TURN/network connectivity, device
permissions and synchronized two-client termination still need verification
with the selected deployment. The app shows unavailable scanning/video states
and does not substitute a public meeting link or pretend a scan succeeded.

Real patient use additionally needs clinical/legal/privacy approval and the
operational controls listed in the README, including current licence review,
mandatory MFA rollout (MFA itself is implemented; see the MFA pass below),
clinical corrections, consent withdrawal and retention,
encrypted database/backups, monitoring and cover/escalation arrangements.
No real account, patient record, external message, server deployment or regulatory
approval was created by these tests.

## Missing-features pass — 19 December 2026

Implemented locally on branch `feature/care-bridge-missing-features` (not
pushed): secure password reset, append-only response corrections requiring
hospital re-acknowledgement, consent withdrawal ending doctor access, and
doctor licence-verification expiry. MFA was not implemented; see
`docs/MFA_DESIGN.md` for the design and the tests it requires.

Observed locally with `DJANGO_SETTINGS_MODULE=config.test_settings`:
117 tests passed (92 pre-existing plus 25 new), Django system checks passed,
`makemigrations --check --dry-run` reported no changes, and Ruff lint and
format checks passed. The browser proof (`scripts/verify_browser.py`) was
not re-run in this pass, and no live ClamAV, LiveKit, SMTP, PostgreSQL or
GitHub Actions result is claimed.

## MFA pass — 19 December 2026

Implemented locally on the same branch (not pushed), following
`docs/MFA_DESIGN.md`: TOTP (RFC 6238, SHA-1, 30-second step, 6 digits,
stdlib only) with per-user secrets stored AES-GCM-encrypted under the
dedicated `MFA_SECRET_KEY`, password-confirmed enrollment showing the
secret/provisioning URI once, ten single-use recovery codes stored as
salted hashes, two-step sign-in with pending-session isolation enforced by
middleware for every view including the owner console, ±1-step drift with
replay rejection, challenge throttling, password reset not bypassing MFA,
disable/regenerate requiring password plus code, audited owner reset, and
optional-by-default policy with `MFA_REQUIRED=1` forcing enrollment.

Observed locally with `DJANGO_SETTINGS_MODULE=config.test_settings`:
133 tests passed (117 before this pass plus 16 new MFA tests covering
enrollment, encryption at rest, wrong/expired/replayed/drifted codes,
recovery-code single use, throttling, pending-session isolation including
`/owner/`, password-reset interaction, disable session invalidation, owner
reset audit and re-enrollment, mandatory-enrollment policy, missing-key
fail-closed behaviour, and the fictional demo sign-in). Django system
checks, `makemigrations --check --dry-run`, Ruff lint/format checks and
`git diff --check` also passed. The browser proof was not re-run in this pass, and no real
authenticator device, live deployment, or mandatory-rollout result is
claimed; MFA remains optional until the owner sets `MFA_REQUIRED=1`.

## Email notifications pass — 19 December 2026

Implemented locally on branch `feature/email-notifications` (not pushed),
after syncing the checkout to the merged `main` (PR #1, merge commit
`53e7468`) and confirming the 133-test baseline. Privacy-safe email
notifications use a transactional outbox (`NotificationOutbox`) created in
the same transaction as each case event and drained by the existing
`process_tasks` worker: new case, accepted, declined, consultation ready,
correction added, video requested, video consent recorded, consent
withdrawn and case cancelled. Emails contain no patient details, hospital
notices go to the case creator only, authorization is re-checked at send
time (stale notices are skipped; generic withdrawal/cancellation notices
still send), users can opt out under Account security, and
`NOTIFICATIONS_ENABLED=0` is a kill switch.

Observed locally with `DJANGO_SETTINGS_MODULE=config.test_settings`:
152 tests passed (133 before this pass plus 19 new notification tests
covering queueing per event/recipient, privacy of subject/body, dedupe,
rollback queueing nothing, worker send/mark-sent, SMTP-failure backoff and
give-up, send-time skipping for disabled/deactivated/revoked/expired
recipients, withdrawal/cancellation still sending, the preference toggle,
and `process_tasks` integration). Django system checks,
`makemigrations --check --dry-run`, Ruff lint/format checks and
`git diff --check` also passed. The browser proof was not re-run in this
pass, and no real SMTP delivery is claimed; that still needs deployment
verification with the worker running.

## MFA QR code pass — 19 December 2026

Implemented locally on branch `feature/mfa-qr-code` (not pushed), after
syncing the checkout to the merged `main` (PR #2, merge commit `dab1acc`)
and confirming the 152-test baseline. MFA enrollment now shows an inline
SVG QR code encoding the existing `otpauth://` provisioning URI, generated
server-side with segno 1.6.6 (BSD 3-Clause, pinned in `requirements.txt`),
alongside the manual setup key. The secret appears in no URL or external
image request, and the enrollment response keeps its private, no-store
headers.

Observed locally with `DJANGO_SETTINGS_MODULE=config.test_settings`:
155 tests passed (152 before this pass plus 3 new tests covering QR and
manual key on the enrollment page with the secret absent from URL-bearing
attributes, deterministic URI-specific QR generation matching segno's
matrix, and anonymous/pending-MFA users being unable to reach enrollment).
Django system checks, `makemigrations --check --dry-run`, Ruff lint/format
checks and `git diff --check` also passed. The browser proof was not
re-run in this pass, and scanning with a real authenticator device is not
claimed.

## Case search and filters pass — 19 December 2026

Implemented locally on branch `feature/case-search-filters` (not pushed),
after syncing the checkout to the merged `main` (PR #3, merge commit
`e538f6c`) and confirming the 155-test baseline. The inbox now searches by
patient name/reference and filters by status, review type, doctor/hospital,
creation date range (Africa/Lagos days), a needs-my-attention quick view and
sorting, over the existing 20-per-page pagination. The search term is
submitted by POST and stored only in the server-side session, so it appears
in no URL, pagination link or request log; filters only narrow the existing
authorized scope, and the inbox update marker still covers the whole
authorized inbox.

Observed locally with `DJANGO_SETTINGS_MODULE=config.test_settings`:
171 tests passed (155 before this pass plus 16 new tests covering
name/reference search, term absence from redirect and pagination URLs,
clear search/all, cross-hospital and other-doctor isolation,
consent-withdrawn and revoked-link exclusion, each filter and combinations,
invalid values, Lagos date boundaries, scoped person choices, pagination,
sorting, empty states, pending-MFA blocking and update-marker stability).
Django system checks, `makemigrations --check --dry-run`, Ruff lint/format
checks and `git diff --check` also passed. The browser proof was not
re-run in this pass.
