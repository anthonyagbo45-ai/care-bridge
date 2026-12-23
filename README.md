# Care Bridge

A separate, focused Django app that bridges the gap between an off-site
doctor and the nurses, community health workers and patient who need them. Each case is a standalone
handover, with patient details, vitals and reports. The doctor accepts the
case, provides a written consultation, messages the bedside care worker on the
case thread, and can use a private video call when appropriate. The
hospital acknowledges the reply.

Each role lands on its own **Dashboard** after sign-in, alongside **Cases**,
**New case** and **Consultation**. Named users sign in as hospital team
members, nurses, community health officers (CHOs), community health
extension workers (CHEWs), or doctors. Each doctor chooses their field or
specialty at registration (editable under **Security**); hospitals can
filter connected doctors by specialty when sending a case. Hospitals link
only to their own engaged doctors; the doctor accepts the link before cases can
be sent. The app does not assess urgency automatically. Emergency treatment and
referral follow the hospital's onsite procedures, without waiting for remote care.


The sign-in page doubles as a landing page: motion imagery of African doctors, feature sections and a prominent sign-in card, built natively (no external fonts or CDN) so it works offline. Animation respects `prefers-reduced-motion` and sign-in works without JavaScript.

## Set up on Linux

Use Python 3.12. No Docker or system installation is needed to run Care
Bridge on your own machine; a production deployment additionally needs the
services in [Production deployment](#production-deployment) below.

```bash
git clone https://github.com/anthonyagbo45-ai/care-bridge.git
cd care-bridge
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python scripts/setup_local.py
python manage.py migrate
python manage.py create_owner
python manage.py runserver --nothreading
```

`create_owner` asks for your real name and email and prompts for a password
(it is never printed or stored in plain text). It refuses to run once an
owner exists. Then open **http://127.0.0.1:8000/** and follow
[First-run onboarding](#first-run-onboarding) to register and approve your
hospital and doctors.

If Ubuntu lacks `ensurepip` and you cannot install system packages, you can use
pip from an existing virtual environment to prepare this new environment. This
does not install packages into that existing environment:

```bash
python3 -m venv --without-pip .venv
/path/to/existing/venv/bin/python -m pip --python .venv install pip -r requirements.txt
source .venv/bin/activate
```

Use the actual path to your existing Python, such as the `venv/bin/python` in
your older project. Then continue with `setup_local.py` and the remaining commands.
For subsequent starts, activate `.venv` and run the server; no reinstallation
or database reset is needed. Preserve `.env`, the database and encrypted report
directory together. Losing `REPORT_ROOT_KEY` loses access to stored report bytes.

## Set up on Windows 11

Install [Git for Windows](https://git-scm.com/download/win) and
[Python 3.12](https://www.python.org/downloads/) (tick **"Add python.exe to
PATH"** during setup). Then, in PowerShell:

```powershell
git clone https://github.com/anthonyagbo45-ai/care-bridge.git
cd care-bridge
py -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python scripts\setup_local.py
python manage.py migrate
python manage.py create_owner
python manage.py runserver --nothreading
```

The `Set-ExecutionPolicy` line is needed once per PowerShell window so Windows
allows the virtual-environment activation script; it affects only that window.
When activation works the prompt starts with `(.venv)`. `create_owner` asks
for your real name and email and prompts for a password (never printed).
Open **http://127.0.0.1:8000/**, sign in as the owner, and follow
[First-run onboarding](#first-run-onboarding). Leave the PowerShell window open while using
the app; Ctrl+C stops the server. For the notification worker, open a second
PowerShell window, `cd care-bridge`, activate the venv the same way, and run
`python manage.py process_tasks --watch`.

## First-run onboarding

1. **Owner** — created with `python manage.py create_owner` above. Sign in,
   turn on MFA under **Security**, and open **/owner/** for approvals.
2. **Hospitals** — the admin adds hospitals in the owner console
   (**/owner/** → Hospitals → Add, tick **Is approved**). Approved hospitals
   appear in the registration list for every user to choose. Anyone whose
   hospital is not in the list can type its name at registration instead;
   it stays unapproved until the admin checks and approves it, and its
   users cannot access cases before then.
3. **Doctor** — each doctor registers with their registration number and
   chooses their field/specialty
   and confirms their email. The owner verifies the registration against the
   authorized source, records a verification reference and licence expiry.
   Registration never self-approves.
4. **Nurses, CHOs and CHEWs** — each bedside care worker chooses
   **Create an account**, selects their role (**Nurse**,
   **Community Health Officer (CHO)** or
   **Community Health Extension Worker (CHEW)**), chooses their hospital
   from the admin's list (or types its name if it is not listed yet), and
   enters their registration number (NMCN for
   nurses, CHPRBN for CHOs/CHEWs). The owner verifies the registration in
   the owner console and records the verification reference and expiry,
   mirroring doctor licence verification. Hospital staff see their care
   team under **Care team** and can deactivate an account immediately when
   someone leaves; deactivation ends case access at once.
5. **Link** — the hospital invites the verified doctor by exact email from
   **Doctors**; the doctor accepts under **Hospitals**. Cases can then be
   sent. Use separate browser profiles to work as hospital, nurse, CHO,
   CHEW and doctor on one machine.

### Testing with imaginary doctors (pre-production only)

While testing locally, you do not need real doctors to try assigning
cases. After the admin has added and approved at least one hospital,
run:

```powershell
python manage.py create_test_doctors
```

This creates three clearly imaginary doctors (names marked "(Test)",
emails like `test.doctor1.<hospital>@carebridge.test`) for **each
approved hospital**, already verified and linked, so cases can be
assigned to them immediately. It prints one shared password for the new
accounts; use `--password <your-choice>` to pick it yourself. Running
it again creates no duplicates. The command refuses to run with
`DEBUG` off unless `--allow-production-test-data` is passed. These are
fictional accounts for a test database only: **delete them before any
real deployment goes live**, and never use them with real patients.

## Changing hospital

A nurse, CHO, CHEW or hospital team member who moves workplace changes
hospital in the app: **Security → Change my hospital**, choose the new
hospital from the admin's approved list, and ask. Either the new
hospital's team (under **Care team → People asking to join**) or the
admin (owner console → Hospital transfer requests) can approve —
whoever decides first. Until approval the user stays at their current
hospital; they can cancel a waiting request and ask again. On approval
they move at once and are reactivated if the old hospital had
deactivated them; their professional-registration verification carries
over. Patient cases stay with the old hospital — the moved user can no
longer see them. Doctors do not transfer: they connect to many
hospitals by invitation.

## The main journey

1. Sign in as a nurse, CHO, CHEW (or hospital team member), land on your
   role dashboard, and choose **New case**. A bedside care worker sees only
   cases they sent or are the named bedside care worker for; hospital
   staff see the hospital's cases. A CHO dashboard also shows the CHEW
   roster and aggregate CHEW case counts for supervision — counts only,
   never patient-case access.
2. Enter the patient details and measured vitals, select the engaged
   doctor — filterable by specialty (staff may also name the bedside care
   worker) — and record the patient's
   or representative's actual sharing decision.
3. Send the case. The hospital sees **Awaiting doctor acceptance**.
4. Sign in as the doctor, open the assigned case and choose **Accept case**.
5. Review the details and available reports. Write the assessment,
   recommendations and follow-up/escalation advice. Confirm the final response
   with the doctor's password.
6. Throughout, the bedside care worker and doctor can message each other on the
   case thread — new observations, condition changes, questions. Messages
   are part of the clinical record and cannot be edited or deleted;
   notification emails carry no message content or patient details.
7. The hospital sees **New updates are available**, chooses **Show updates**,
   reads the reply and confirms it has been seen. The response is retained and
   cannot be overwritten. If the doctor later needs to correct it, they add a
   separate dated correction (with reason and password confirmation); the
   original stays on record and the hospital must acknowledge the correction.

The app does not promise that a doctor is online or will respond within a
particular time. The hospital remains responsible for monitoring pending cases
and using its agreed cover/escalation arrangements.

## Doctor availability and on-call

Doctors set their availability on the **Availability** page: a manual status
(**Available**, **Busy** or **Off duty**, optionally until a chosen time —
1 hour, 4 hours, end of today, or a specific Africa/Lagos time — with a
short note such as "in theatre"; never put patient details in the note),
plus recurring weekly on-call windows. A window whose end is earlier than
its start crosses midnight (for example Friday 19:00 to Saturday 07:00).

The status hospitals see is resolved in this order: an unexpired manual
status wins; otherwise an active on-call window shows **On call**;
otherwise a doctor who has windows shows **Off duty** outside them; a
doctor who has set nothing shows **Availability not set**. All times are
Africa/Lagos time.

Only hospitals with an active link to the doctor can see this status: in
the doctor picker on **New case**, on the **Doctors** page, in the inbox
and on the case page. Sending a case to an off-duty doctor is never
blocked — the only locum may still be the right choice — but the sender
must tick an explicit acknowledgement that the doctor may not respond
promptly. Availability is re-checked when the case is submitted (it may
have changed since the form loaded), the doctor's status at send time and
any acknowledgement are recorded on the case, and the notification email
is still sent. A busy doctor shows a warning but needs no acknowledgement.
Availability is self-reported: it does not promise the doctor is online or
will respond within a particular time.

## Searching and filtering cases

The inbox can be searched by patient name or hospital reference (partial,
case-insensitive) and filtered by status, review type, assigned doctor
(hospital view) or hospital (doctor view), and creation date range, with a
**Needs my attention** quick view and newest/oldest/recently-updated sorting.
Results are paginated 20 per page with a result count and an active-filter
summary. Search and filters only ever narrow the cases your account is
already authorized to see.

The search term is a patient identifier, so it is submitted by POST and kept
in your server-side session: it never appears in the page address, browser
history, pagination links or request logs. The non-sensitive filters travel
in the address so a filtered view can be paged through. Use **Clear search**
or **Clear all** to remove the stored term. Date filters use Africa/Lagos
calendar days. The open-page update check still watches your whole inbox, so
a change to a case outside the current filter can still prompt a refresh.

## Urgency and response-time escalation

Every case has an urgency chosen by the hospital on **New case**:
**Routine**, **Urgent** or **Critical**. Critical means an immediate
threat to life or limb: follow onsite emergency procedures first — this
app does not replace emergency care, and no target below is a promise
that a doctor will respond in time.

| Urgency | Accept within | Respond within |
| --- | --- | --- |
| Critical | 10 minutes | 30 minutes |
| Urgent | 30 minutes | 2 hours |
| Routine | 4 hours | 24 hours |

Accept-by runs from when the case is assigned (or reassigned);
respond-by runs from acceptance. Operators can tune the targets with
the `*_ACCEPT_MINUTES` / `*_RESPOND_MINUTES` settings in `.env.example`.

The `process_tasks` worker (which must be running, see Email
notifications) checks waiting cases: at the target it emails the doctor
a reminder; at twice the target it escalates — emailing both the doctor
and the hospital user who created the case — and the case is flagged
**Escalated** in the inbox and on the case page. Each stage fires once
per assignment; if the worker first sees a case already past escalation,
only the escalation is sent. Emails stay privacy-safe: they include the
urgency level (not patient-identifying) and no name, reference or
clinical detail, and they are skipped at send time if the case has been
accepted, answered, cancelled, consent-withdrawn, or the doctor's link
or licence is no longer current. Turning email notifications off stops
the emails, but the in-app overdue/escalated flags still show.

The inbox shows an urgency badge, waiting time and overdue state, can be
filtered by urgency, and **Needs my attention** puts critical and
overdue cases first. Hospital staff can raise or lower urgency while a
case is waiting (audited; the doctor is notified; timers keep running
from assignment/acceptance — raising resets the reminder stages for the
tighter target). Staff can also **reassign** a case that is awaiting
acceptance — including one the doctor declined — to another linked,
verified doctor: the previous doctor loses access immediately and gets a
generic notice, timers restart, and the off-duty acknowledgement rule
applies to the new doctor. Consent-withdrawn cases cannot be
reassigned. The case page shows targets, waiting/escalation state and a
timeline of case events.


## Updates without losing your place

The case inbox and consultation page check for changes about every 15 seconds
while visible. A small **New updates are available** message offers **Show
updates** when a case, reply, report scan result or call state changes. The page
never refreshes itself, so an unfinished written response stays where it is.
If you choose to refresh after typing, a confirmation warns that the unfinished
entries will be lost. Refresh always opens the case safely with a GET request,
including after an unsuccessful response submission.

Checks pause when the tab is hidden, retry more slowly after a connection
failure, and stop if your access is withdrawn. The check returns an opaque change
marker after checking current permissions; it sends no patient details or
consultation text. **Refresh** also works when JavaScript is unavailable.
These are open-page alerts. They do not establish that a doctor has seen a
case or guarantee a response time. Email notifications (below) cover the
closed-browser case, but they also do not guarantee a response time.

## Email notifications

Care Bridge emails the person who needs to act next, so a closed browser does
not hide a waiting case. For patient privacy these emails **never contain
patient details** — no name, reference, complaint, vitals or report names —
only a generic line, the urgency level where relevant, and a sign-in link.

| Event | Emailed to |
| --- | --- |
| New case assigned | Assigned doctor |
| Case accepted / declined | Hospital user who created the case |
| Consultation ready | Hospital user who created the case |
| Correction added | Hospital user who created the case |
| Video requested by the doctor | Hospital user who created the case |
| Video consent recorded | Assigned doctor |
| Consent withdrawn | Assigned doctor (generic; links to the inbox) |
| Urgency changed | Assigned doctor |
| Case reassigned away | Previous doctor (generic; links to the inbox) |
| Accept/respond reminder (target passed) | Assigned doctor |
| Accept/respond escalation (2× target) | Assigned doctor and hospital case creator |
| Case cancelled | Assigned doctor (generic; links to the inbox) |
| Doctor invited to connect | Invited doctor (names the hospital; accept/decline under **Hospitals**) |
| Hospital change requested | Destination hospital's team |
| Hospital change approved / not approved | The user who asked to move |

Hospital notifications go to the case creator only, not every staff member,
to avoid inbox spam. Nobody is emailed about their own action. Users can
turn notifications off under **Security**; the setting is respected both
when a notification is queued and again when it is sent.

Notifications use a transactional outbox: the notification row is created in
the same database transaction as the case event, and the existing worker
sends it, so an SMTP outage delays mail instead of losing it:

```bash
python manage.py process_tasks --watch
```

A real deployment therefore needs both the worker running and configured
SMTP delivery (`EMAIL_*` settings and a correct `SITE_URL` for links); the
local setup prints mail in the server terminal instead. Failed sends retry
with backoff (up to 5 attempts) and then stay visible as failed in the owner
console's read-only notification list. Delivery is at-least-once: a crash
after the mail server accepts a message can produce one duplicate. Before
sending, the worker re-checks that the recipient is still active, verified,
subscribed and still authorized for the case; stale notices are skipped
instead of sent. The generic withdrawal/cancellation notices still send,
because the doctor needs to know the case is gone. Set
`NOTIFICATIONS_ENABLED=0` as a kill switch: nothing is queued or sent.

## Accounts and owner setup

Public registration requires email confirmation before sign-in. The local email
backend prints the activation link in the server terminal; it does not deliver
mail. A real deployment needs configured SMTP delivery.

Create the trusted owner through the server (first run only; it refuses
once an owner exists):

```bash
python manage.py create_owner
```

Open **http://127.0.0.1:8000/owner/**. Add hospitals there (approved ones
appear in the registration list), approve hospitals users typed at
registration after independent checks, and verify the doctor's registration using the authorized source and a
recorded verification reference. Registration does not self-approve a doctor or
hospital. The owner can create named colleagues under the same approved hospital.
Patient cases and consultation bodies are not registered in this approval admin.

The hospital's **Doctors** page invites an existing verified doctor by exact
email; the doctor is emailed the invitation and accepts on **Hospitals**. Revoking this link denies the doctor's
old case and report links while preserving the hospital's records.

Forgotten passwords can be reset from the sign-in page. The request result is
identical whether or not the email matches a confirmed account. Reset links
expire after one hour, work once, and resetting signs out the account's other
sessions. Requests and confirmations are rate-limited.

When the owner verifies a doctor they must also record when that licence
verification expires. After that time the doctor is no longer offered for new
cases and cannot accept or respond to cases until the owner re-verifies them;
the doctor sees an expiry message on their **Hospitals** page. Doctors verified
before expiry dates existed keep working until the owner next saves their
verification, at which point an expiry is required — check existing doctors
and set their dates promptly after upgrading.

## Multi-factor authentication (MFA)

Every account (hospital staff, doctors and the owner) can turn on TOTP
multi-factor authentication from **Security** in the top navigation:
confirm your password, scan the QR code with an authenticator app
(Google Authenticator, Authy, Microsoft Authenticator or similar; the
secret key is also shown for manual setup-key entry, account name is your
email, issuer "Care Bridge"), enter a
6-digit code, and save the ten single-use recovery codes shown once.
Signing in then needs the password and a code; until the code succeeds the
session cannot reach cases, reports, video, links or the owner console.
Codes allow one time step of clock drift, each code works once, and
challenge attempts are rate-limited. A password reset never bypasses MFA.
Turning MFA off or regenerating recovery codes needs the password and a
current code, and turning it off signs out other sessions. A locked-out
user's MFA can be reset by the owner in the owner console (select the user,
"Reset MFA") after an out-of-band identity check; the reset is audited and
signs out that user's sessions.

MFA secrets are stored only encrypted (AES-GCM) under the dedicated
`MFA_SECRET_KEY` environment key — a base64url-encoded 32-byte key,
different from `REPORT_ROOT_KEY`; `python scripts/setup_local.py` generates
one locally (and appends one to an existing `.env` that lacks it). Back this
key up securely with the rest of your configuration: **losing it means MFA
users must sign in with a recovery code and re-enroll, or the owner resets
their MFA.** Without a valid key, accounts without MFA sign in normally but
enrollment and authenticator-code verification fail closed (recovery codes
still work); nothing is ever stored in plaintext or derived from the Django
secret key.

MFA is optional by default so existing accounts are not locked
out. To require it for everyone, set `MFA_REQUIRED=1` (with a valid
`MFA_SECRET_KEY`; the app refuses to start otherwise) — accounts without
MFA are then sent to enrollment before they can use the app. Recommended
rollout: announce a grace period with `MFA_REQUIRED=0` while everyone
enrolls from **Security**, check the owner console's "MFA on" column, then
set `MFA_REQUIRED=1`. Decide how shared ward devices are handled before
mandating it; each named user still needs their own authenticator or
recovery codes.

## Consent withdrawal

If the patient or representative withdraws consent, hospital staff record it
on the case (method, party, optional note). Withdrawal is recorded once and
cannot be undone in the app; sharing again needs a new case with fresh
consent. The doctor immediately loses access to the case, its reports and
video, any active video session is ended for provider cleanup, and further
uploads, video consent, acceptance, responses and corrections are blocked.
The hospital keeps its own record, including any response already given, and
can still acknowledge or cancel it. Whether already-shared records must be
deleted or retained is a legal/clinical policy decision for the deployment —
this app preserves the hospital record and audit events rather than deleting
clinical history.

## Patient reports

PDF, PNG and JPEG uploads are bounded and format-validated in an isolated process,
then encrypted in a private directory outside static files. A report becomes
viewable/downloadable only after a real ClamAV scan succeeds. It stays private
when the scanner is unavailable. The app does not send patient reports to a
public scanning website.

Configure a current ClamAV daemon on the application host using `CLAMAV_HOST`
and `CLAMAV_PORT` in `.env` (loopback only). An existing native ClamAV installation
can be used; Docker is not required. Your hosting/IT operator must maintain
official, current antivirus definitions. Run the worker in a second terminal:

```bash
source .venv/bin/activate
python manage.py process_tasks --watch
```

This also retries video-room cleanup. Until a real scanner is configured, the
local setup shows reports waiting for a scan. Positive unit-test scan
results use controlled test doubles; they are not real antivirus evidence.

## Video calls

Written consultations work without a media provider. There are two ways to
configure video: a local LiveKit server on your own machine, or a private
LiveKit service over HTTPS for production.

### Local video on Windows 11

`python scripts\setup_local.py` also generates the local LiveKit settings:
it appends `LIVEKIT_URL=ws://127.0.0.1:7880`,
`LIVEKIT_API_URL=http://127.0.0.1:7880`, a generated API key/secret and
`LIVEKIT_EXPLICIT_ROOMS_CONFIRMED=1` to `.env`, and writes the matching
server config to `livekit.local.yaml` (loopback bind, `room.auto_create:
false` so join tokens can never recreate an ended room, RTC TCP 7881 and
UDP 50000-60000). Existing values are never overwritten, and both files are
gitignored because they contain the secret. Plain `ws://`/`http://` LiveKit
addresses are accepted **only** for loopback hosts while `DJANGO_DEBUG=1`;
any other host, or DEBUG off, still requires `wss://`/`https://`.

1. Download `livekit_1.14.1_windows_amd64.zip` from the official
   [LiveKit releases](https://github.com/livekit/livekit/releases/tag/v1.14.1)
   (a newer 1.x release is fine), unzip it, and put `livekit-server.exe` in
   the `care-bridge` folder.
2. In a PowerShell window in that folder, start LiveKit **first** and leave
   it running:

   ```powershell
   .\livekit-server.exe --config livekit.local.yaml
   ```

   If Windows Firewall asks, allow access on private networks. The server
   listens on 127.0.0.1:7880 (signalling/API), TCP 7881 and UDP 50000-60000
   (media, with TCP fallback).
3. In a second PowerShell window, activate the venv and start Django
   (`python manage.py runserver --nothreading`). Restart Django after running
   `setup_local.py`, because `.env` is read at startup. Optionally run
   `python manage.py process_tasks --watch` in a third window; it also
   retries video-room cleanup.
4. In the app: as the hospital, create a case with review type **Video** and
   tick the video-consent box; as the doctor (second browser profile),
   accept the case, open it, choose **Open video controls**, then **Start
   and join video** and allow camera/microphone. As the hospital, open the
   case and choose **Open video consultation**, then **Join video**. The
   reports/test results panel sits beside the call; a scan-passed report
   opens in the panel without reloading the call.

Troubleshooting: "Video is not configured" means Django did not see the
LiveKit settings — re-run `python scripts\setup_local.py` and restart
Django. If joining fails, check the LiveKit window is still running and was
started before you clicked join. On one machine both profiles share one
camera/microphone: use headphones, mute one side to avoid echo, and if the
second profile cannot open the camera, that is a device-sharing limit, not
an app error — try a phone on the same network only with a properly
configured (non-loopback) deployment, never by exposing this local setup.
Camera/microphone permission is per browser profile; check the browser's
site settings for `127.0.0.1` if no prompt appears.

On Linux the same flow works with the `livekit_1.14.1_linux_amd64.tar.gz`
release asset: `./livekit-server --config livekit.local.yaml`.

### Production video

Real video requires a private LiveKit service and HTTPS. Set these values
privately in `.env`:

```text
LIVEKIT_URL=wss://your-approved-livekit-host
LIVEKIT_API_URL=https://your-approved-livekit-host
LIVEKIT_API_KEY=...
LIVEKIT_API_SECRET=...
LIVEKIT_EXPLICIT_ROOMS_CONFIRMED=1
```

Set the confirmation only after your operator has verified that rooms cannot
be automatically recreated by old join tokens (`room.auto_create: false`).
A real deployment also needs TURN for participants behind restrictive NATs,
managed secrets, and monitoring. The loopback local setup above must not
be exposed to a network; use the production configuration for real calls.

Rooms allow two participants, use opaque identifiers and short-lived join
tokens, and disable recording in this app. Secrets stay on the server. No
public meeting link is used.

After the doctor accepts a case, the doctor can request video and the
clinical team records its separate consent. The doctor starts the room; the
hospital joins. The video page has a side panel beside the call (stacked
below it on small screens) showing the patient summary — name, reference,
age, presenting complaint and vitals — and the reports/test results list. A
report that has passed its malware scan can be viewed in an embedded preview
inside the panel without leaving or reloading the call, or downloaded;
reports still waiting for a scan, with an unavailable scanner, or rejected
stay blocked with the reason shown, exactly as on the case page. The preview
is served privately and its content-security policy only allows this site
itself to frame it. The panel is shown whether or not a video provider is
configured, so the layout can be checked locally before LiveKit is set up.
Either side can end the session. Failed provider cleanup remains visible and
blocks finalizing the response until cleanup succeeds. Run the worker above
while testing calls. Sessions expire after one hour.

A local LiveKit server (v1.14.1) was run against this app during
development: the room was explicitly created through the API, join tokens
were issued for the doctor and hospital and refused for an outsider, a token
for a never-created room was rejected by the server (explicit rooms), and
ending the session deleted the room. Media peer-connection, camera,
microphone, two-device connectivity and TURN/NAT behaviour still need
testing on real devices; see `docs/VERIFICATION.md`. A written reply remains
possible when no call was started; it must accurately document what was
assessed and any limitations.

### Live translation during video calls

When the patient speaks Hausa, Igbo, Yoruba, Nigerian Pidgin or another
language, the bedside nurse (or doctor) can start **live translation** on
the video page after confirming the patient's consent. The browser sends
short (~6-second) microphone clips to Care Bridge; the server transcribes
them with the configured speech-to-text provider, translates the text to
English, and returns captions that both participants see (relayed over the
call's data channel). An optional toggle reads the English aloud using the
browser's own voice. Captions arrive in short chunks, not word-by-word.

**AI translation is an aid, not an interpreter.** Accuracy for Nigerian
languages is imperfect — published word-error rates are roughly 19%
(Hausa), 25% (Yoruba) and 29% (Igbo) on clean read speech with the best
current provider, and real ward audio (noise, dialect, code-switching,
illness) will be worse. Numbers, dosages and symptoms must always be
verified with the nurse or patient before acting. The panel shows this
warning permanently.

Configure it in `.env` (all values server-side only; without them the
panel reports "not configured" and video is unaffected):

```text
# Speech-to-text: choose ONE provider.
TRANSLATION_STT_PROVIDER=elevenlabs
ELEVENLABS_API_KEY=<your ElevenLabs key>
#ELEVENLABS_STT_MODEL=scribe_v2
# …or the Lagos-based Intron Sahara (supports Pidgin + code-switching;
# API key is arranged by contacting Intron; language must be selected,
# auto-detect is not available with this provider):
#TRANSLATION_STT_PROVIDER=intron
#INTRON_API_KEY=<your Intron key>

# Translation step: any OpenAI-compatible chat endpoint.
TRANSLATION_MT_BASE_URL=https://api.openai.com/v1
TRANSLATION_MT_API_KEY=<your key>
TRANSLATION_MT_MODEL=<a small, fast chat model>
```

Notes for the owner:

- **Cost**: you pay the providers per use — speech-to-text is typically
  billed per minute of audio and translation per chunk of text. A
  10-minute translated call is roughly 10 minutes of transcription plus
  ~100 small translation requests. Check current provider pricing before
  enabling; Intron pricing is arranged directly with them.
- **Language support varies**: Nigerian Pidgin works with Intron; with
  ElevenLabs it may be rejected, in which case captions show a clean error
  and the call continues. Auto-detect needs ElevenLabs.
- **Privacy / NDPA**: audio clips and transcripts go to the configured AI
  providers, which makes them data processors for sensitive health data —
  contracts, retention terms and cross-border transfer need review before
  real patient use (see `docs/CLINICAL_SAFETY.md`). Care Bridge itself
  stores neither the audio nor the captions; the audit trail records only
  that translation was used, by whom, and in which language.
- **Verify provider APIs**: the Intron request/response shape should be
  confirmed against Intron's current documentation when the key is issued;
  ElevenLabs Scribe language codes (`ha`/`ig`/`yo`) should be re-checked
  against their docs at setup.

## Development checks

```bash
python -m pip install -r requirements-dev.txt
DJANGO_SETTINGS_MODULE=config.test_settings python manage.py test
DJANGO_SETTINGS_MODULE=config.test_settings python manage.py makemigrations --check --dry-run
python scripts/verify_browser.py
ruff check .
ruff format --check .
```

Browser checks require Chromium on the development machine. They run against
a disposable test database with generated keys; only masked captures remain
after cleanup. No application database is opened by the test settings.
See [verification](docs/VERIFICATION.md) for observed results and limits.

## Production deployment

Before real patient use, work through the
[clinical safety & guidelines alignment checklist](docs/CLINICAL_SAFETY.md)
(go-live gate: consent, NDPA privacy, licence checks, security/operations, and
external clinical/legal/data-protection sign-off), including current
practitioner-licence and hospital checks, mandatory MFA rollout (implemented —
see [the MFA note](docs/MFA_DESIGN.md) — but optional until `MFA_REQUIRED=1`),
a retention/deletion procedure, and monitoring. Deploy with HTTPS, encrypted PostgreSQL
storage/backups, shared rate limiting, SMTP and managed scanner/media services.
Production configuration rejects SQLite. Set `DJANGO_DEBUG=0`, a strong
`DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS` for your domain, `SITE_URL` to
your HTTPS address, `DATABASE_ENGINE=postgresql` with its `DB_NAME`/`DB_USER`/`DB_PASSWORD`/
`DB_HOST`/`DB_PORT` values, SMTP `EMAIL_*` settings, `MFA_SECRET_KEY` (backed up securely),
ClamAV, and LiveKit `wss://`/`https://` URLs, and run the
`process_tasks --watch` worker continuously alongside the web process. Deployment alone does not establish
Nigerian regulatory approval; the checklist's clinical, legal and
data-protection sign-off must be completed by qualified reviewers.
