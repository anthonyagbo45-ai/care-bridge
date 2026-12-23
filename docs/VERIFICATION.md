# Care Bridge verification — 15 November 2026

Care Bridge is built in the `care-bridge` repository as a ready-to-use
application for hospital teams and their locum doctors. It does not import MEDBRIDGE application modules.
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
email confirmation and browser titles. Existing account addresses, environment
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
fail-closed behaviour, and sign-in without MFA when not required). Django system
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

## Video reports side panel pass — 19 December 2026

Implemented locally on branch `feature/video-reports-panel` (not pushed),
from merged `main` (PR #4, merge commit `34fffd6`, 171 tests). The video
consultation page is now two-column on desktop (call area plus a side panel,
stacking on small screens). The panel shows the patient summary (name,
reference, age, presenting complaint, vitals) and the reports/test results
list with the same scan-state rules as the case page: only scan-passed
reports get preview/download links. A clean report opens in an embedded
same-origin iframe preview inside the panel via progressive-enhancement
JavaScript (without JavaScript the link opens the preview in a new tab), so
the call page is not left or reloaded. No CSP change was needed: the page
policy already allows same-origin framing via `default-src 'self'`, and the
preview response keeps `frame-ancestors 'self'` with sandboxing. The panel
renders whether or not LiveKit is configured; video start/token/end,
consent gating and page authorization are unchanged. Windows 11 PowerShell
run instructions were added to the README alongside the Linux ones.

Observed locally with `DJANGO_SETTINGS_MODULE=config.test_settings`:
177 tests passed (171 before this pass plus 6 new tests covering panel
summary/vitals/reports for hospital and doctor, non-clean states blocked
without links, cross-hospital/other-doctor isolation, consent-withdrawn and
revoked-link exclusion, panel presence with video unconfigured, preview
authorization and CSP, and pending-MFA blocking). Django system checks,
`makemigrations --check --dry-run`, Ruff lint/format checks and
`git diff --check` also passed. A live LiveKit call, real camera/microphone
and the in-browser preview rendering were not verified in this pass.

## Local LiveKit pass — 19 December 2026

Implemented locally on branch `feature/video-reports-panel` (not pushed),
on top of the reports side panel (177 tests). Plain `ws://`/`http://`
LiveKit URLs are now accepted only when the host is loopback
(127.0.0.1/localhost/::1) **and** Django DEBUG is on; non-loopback hosts
and DEBUG-off still require `wss://`/`https://`, and the CSP `connect-src`
mirrors exactly that rule. `scripts/setup_local.py` now also appends the
local LiveKit settings to `.env` (never overwriting existing values;
a non-local/production LiveKit configuration is left untouched) and writes
a gitignored `livekit.local.yaml` with matching generated credentials,
loopback bind, port 7880, RTC TCP 7881, UDP 50000-60000, loopback ICE
candidate and TCP fallback enabled, and `room.auto_create: false`
(explicit rooms; key verified against the server binary's own help).

Observed locally: the official LiveKit server **v1.14.1** Linux amd64
release asset was downloaded from GitHub, its SHA-256 matched the release
`checksums.txt`, and it was run with a scratch generated config (the local
`.env`/database were not touched). Against a scratch Django database with
test accounts: `media.configured()` was true with the loopback
ws/http URLs in DEBUG; a video case session was started and the room was
explicitly created through the LiveKit API; join tokens were issued for
the assigned doctor and the hospital user and refused
(`PermissionDenied`) for an outsider doctor; both participants' signaling
reached the server (RTC sessions started server-side); a valid token for a
never-created room was rejected by the server with 404 "requested room
does not exist", proving explicit rooms; ending the session returned
cleanup `DONE` and the server then listed zero rooms.

Not proven: the media peer-connection did not complete in this sandbox
because outbound UDP `sendto` is prohibited here (verified directly:
`PermissionError`), so no audio/video media flowed; the Python RTC SDK
also does not exercise the browser client's ICE-TCP fallback. Real
camera/microphone, two-browser-profile and two-device calls, and TURN/NAT
behaviour remain to be tested on John's Windows 11 machine using the
README's local LiveKit steps (official `livekit_1.14.1_windows_amd64.zip`
asset confirmed present in the same release). The `livekit` RTC SDK
(1.4.0) was installed into the local venv only for this proof; it is not
a project dependency.

## Doctor availability / on-call pass — 19 December 2026

Implemented locally on branch `feature/doctor-availability` (not pushed), on
top of merged PR #5 (185 tests). Doctors set a manual status
(Available/Busy/Off duty, optional until — 1h/4h/end of day/custom
Africa/Lagos time — plus a short note with a no-patient-details warning)
and recurring weekly on-call windows, including overnight windows
crossing midnight. Effective status resolution: unexpired manual status,
then active window ("On call"), then off duty if the doctor has windows,
else "Availability not set". Hospitals see the status only for doctors
with an active link (doctor picker, Doctors page, inbox, case page).
Sending to an off-duty doctor requires a server-enforced acknowledgement
re-checked at submit time, recorded on the case with the status at send
time; it is never a hard block and the notification still queues. Busy
warns without a checkbox. A doctor's availability can be set to Available from the Availability page. This pass
also removed a duplicated filter/inbox block that had shipped in the
case-list template in PR #4.

Observed locally: 16 new tests in `care/test_availability.py` cover
resolution (manual over window, expired manual fallback, overnight
window, Lagos timezone boundary), doctor-only access, window validation
(duplicate, empty, delete-own-only), pending-MFA block, active-link-only
visibility, picker labels, off-duty acknowledgement
required/enforced/recorded with notification still queued, busy/not-set
no-friction paths, status changing between form load and submit, and
case-detail/inbox badges. Full suite: 201 tests pass.

Not proven: browser rendering of the new page/badges and the
progressive-enhancement JavaScript on the case form (the acknowledgement
checkbox is visible and server-enforced without JavaScript), and real
doctors keeping their status current — availability is self-reported and
does not guarantee a response time.

## Urgency + response-time escalation pass — 20 December 2026

Implemented locally on branch `feature/urgency-escalation` (not pushed),
on top of merged PR #6 (201 tests). Cases carry Routine/Urgent/Critical
urgency (existing cases default Routine; `assigned_at` backfilled from
creation, `accepted_at` from the earliest ACCEPTED audit event).
Targets: Critical 10m/30m, Urgent 30m/2h, Routine 4h/24h
(accept/respond), env-tunable. The `process_tasks` worker runs the
escalation engine before draining the outbox: stage 1 reminder to the
doctor at the target, stage 2 escalation to doctor + hospital case
creator at twice the target, each once per assignment/acceptance epoch
(stage markers set in the queueing transaction, per-case row locks;
first sight past stage 2 escalates without a late reminder). Emails
include the urgency level only; send-time rechecks skip
accepted/responded/cancelled/withdrawn/revoked/licence-expired/opted-out
recipients. Hospital staff can raise/lower urgency on waiting cases
(audited, doctor notified, timers from original assignment/acceptance,
raising resets stages) and reassign pending or declined cases to
another linked verified doctor (previous doctor loses access
immediately, generic notice, timers reset, off-duty acknowledgement
enforced; consent-withdrawn blocked). Inbox/detail show urgency badges,
waiting/overdue labels, targets, escalation state and a case timeline;
urgency filter added; Needs-my-attention orders critical/overdue first.

Observed locally: 27 new tests in `care/test_urgency_escalation.py`
cover target computation, creation/change permissions and audit,
stage timing before/at/after with explicit worker `now`, once-only
stages and reruns, skip conditions, opted-out and revoked-link
handling, email privacy (urgency present, patient details absent),
reassignment access/notifications/timer reset/off-duty
acknowledgement/declined revival, filter/ordering/badges/timeline, and
pending-MFA block. Full suite: 228 tests pass (201 existing + 27 new).

Not proven: browser rendering of badges/forms, real SMTP delivery of
reminder/escalation mail, worker scheduling in deployment (escalation
only fires while `process_tasks` runs), and whether the default targets
fit real clinical cover arrangements — they are configurable service
targets, not guarantees.

## Landing page redesign (2026-12-20)

The sign-in page is now a Webflow-style landing page built natively in
Django templates/CSS/JS (no external fonts, CDN or Webflow account, so it
works offline and under the existing CSP): hero with Ken Burns motion
imagery of African doctors (`static/img/landing/*.svg`, optimized to
~220 KB total), floating glass status cards, capability marquee,
scroll-reveal feature sections, how-it-works steps, security section and
CTA. The sign-in form, CSRF, errors and account links are unchanged and
work without JavaScript; all animation is disabled under
`prefers-reduced-motion`. Observed: 4 new tests in
`accounts/test_landing.py` (imagery/sections/form render, assets exist,
reduced-motion CSS/JS present, no inline styles or external assets, CSP
intact, valid/invalid sign-in). Not proven: visual rendering in a real
browser (sandbox screenshots blocked) — check on Windows, including
mobile widths.

Clinical safety and go-live readiness are tracked separately in
[CLINICAL_SAFETY.md](CLINICAL_SAFETY.md) — an engineering checklist with honest
implemented/partial/not-yet/external-sign-off status per item. Passing tests
here do not establish clinical, legal, or regulatory approval.


## Nurse role and case messaging

Verified by `care/test_nurse_role.py`: nurse registration at an approved
hospital with NMCN number (unapproved hospital rejected), owner-verification
gate, expiry pausing case sending/messaging, least-privilege scoping
(own + named bedside cases only), staff naming a bedside nurse, nurse
acknowledgement and consent withdrawal, hospital deactivation ending
access immediately, append-only nurse↔doctor messages with audit events,
privacy-safe message notification emails (no content or patient details),
consent withdrawal closing messaging, video-room access for the bedside
nurse, and pending-MFA isolation for nurse accounts. Real NMCN register
checks and real expiry dates remain an owner process (see
`docs/CLINICAL_SAFETY.md` §5.3).

## Live translation pass — 20 December 2026

Verified by `care/test_translation.py` with mocked providers (no real
audio, keys, or provider calls): ElevenLabs and Intron request shapes
(multipart fields, server-side key headers), translation step with the
faithful-translation prompt, English skipping translation, silence as an
empty caption, not-configured 503 with setup message, provider failure as
a generic 502 with the provider payload discarded, outsider/other-hospital
403, consent withdrawal and cancellation blocking both sides, no active
call blocking, bad type/oversize/bad language rejection, 30/min rate
limit, audit event recording use + language only (once per 10 minutes, no
transcript in audit or logs), and the video page panel (languages, consent
checkbox, verify-critical-details warning, not-configured notice, no keys
in page). The LiveKit join grant now allows the data channel so captions
can relay between the two participants; this is asserted in
`care/test_media.py`.

Not proven: real provider accuracy/latency for Hausa/Igbo/Yoruba/Pidgin
ward speech (needs owner API keys and real speakers), Intron's current
request/response shape against their live docs, browser microphone
capture and caption relay in a real two-device call, and speech-synthesis
voice quality. Captions are chunked (~6 seconds), not word-by-word
streaming.

## Community health workers, doctor specialty and dashboards

CHO and CHEW are first-class verified bedside roles (CHPRBN registration,
owner verification with expiry, facility deactivation), sharing the nurse
least-privilege case scope: own + named bedside cases only. CHO supervision
on the CHO dashboard is aggregate CHEW case counts plus the CHEW roster —
no patient details and no case access. Doctors choose a field/specialty at
registration (required, Other needs detail), can edit it under Security,
and it is shown in doctor pickers/lists/case pages with specialty filters
on the Doctors page and New case; pre-existing doctors without a specialty
are prompted, not locked out. Every role lands on its own dashboard after
sign-in (next= still respected); dashboard counts reuse the authorized
case scope. Covered by `care/test_community_health.py`.
