# Care Bridge — clinical safety & guidelines alignment checklist

> **Disclaimer — read first.** This is an engineering go-live gate checklist,
> not legal, clinical, or regulatory advice, and it does **not** claim
> compliance with or certification under any law, guideline, or standard.
> Before any real patient use, Care Bridge needs review and written sign-off
> from a qualified Nigerian clinician, a Nigerian medical-lawyer, and a
> data-protection professional, verified against primary sources (statutes,
> gazetted guidelines, regulator publications). Some secondary web summaries
> of Nigerian health regulation conflict with each other; where this document
> is uncertain it says "confirm with reviewer" rather than guessing. No item
> marked ✅ below is a substitute for that external review.

**Core concept.** Care Bridge exists so a doctor who is not on site can still
communicate with the nurses and the patient who need them — bridging the gap
between the ward and the off-site (locum) doctor, safely and in line with
medical and health guidelines.

**Status key**

- ✅ **Implemented** — present in the app today (feature cited).
- 🟡 **Partial** — partly implemented, or implemented but not yet proven in
  deployment / on real devices.
- ⬜ **Not yet / owner decision** — not built, or needs a decision from the
  project owner or hospital management.
- 🏥 **External sign-off required** — only a qualified external reviewer,
  regulator, or hospital authority can close this item.

## 1. Purpose, scope, and limits

| # | Item | Status |
|---|------|--------|
| 1.1 | Purpose stated: a communication bridge between the on-site team (nurses/hospital staff, patient at the bedside) and an off-site doctor — case handover, written consultation, optional video with reports at the side. | ✅ (Cases, New case, Consultation screens) |
| 1.2 | The app is **not** an emergency service. Critical cases show an onsite-emergency-procedures warning; emergency care must never wait for the app. | ✅ (critical urgency disclaimer) / 🏥 (hospital emergency protocol alignment) |
| 1.3 | The app is **not** AI diagnosis or clinical decision support. No automated diagnosis, triage scoring, or treatment suggestion is generated. | ✅ (no such feature exists; keep it that way without separate clinical/regulatory review) |
| 1.4 | The bedside team retains clinical responsibility for the patient; the remote doctor advises/consults within an agreed scope. Responsibility boundaries written into hospital policy and doctor engagement terms. | ⬜ / 🏥 |
| 1.5 | Defined scope of cases suitable for remote consultation, and exclusions (e.g. presentations that always require physical examination or immediate onsite review), agreed by the clinical lead. | ⬜ / 🏥 |
| 1.6 | Alignment with the National Telemedicine Guidelines (reported approved November 2026; full text to verify against the primary publication when available — confirm scope, provider, consent, and record-keeping requirements with reviewer). | 🏥 |

## 2. Clinical safety

| # | Item | Status |
|---|------|--------|
| 2.1 | Urgency triage on every case (Routine / Urgent / Critical) chosen by the sending team, changeable later with audit trail and doctor notification. | ✅ |
| 2.2 | Onsite emergency escalation procedure exists independent of the app (who is called, in what order, if the patient deteriorates), displayed/known on the ward. | ⬜ / 🏥 |
| 2.3 | Response targets per urgency (defaults: Critical accept 10m/respond 30m, Urgent 30m/2h, Routine 4h/24h) understood as **service goals, not guarantees**, clinically tuned and approved by the clinical lead. | 🟡 (env-tunable in app; clinical tuning not done) |
| 2.4 | Automatic escalation when targets are missed: reminder to doctor at target, escalation to doctor + hospital case creator at 2× target, flagged in the UI. | ✅ (only fires while the `process_tasks` worker runs — see 6.7) |
| 2.5 | Reassignment path when a doctor declines or does not respond: pending/declined cases can move to another linked, licence-current doctor; previous doctor loses access immediately; timers reset. | ✅ |
| 2.6 | Doctor availability honesty: Available/Busy/Off duty + on-call windows are self-reported; sending to an off-duty doctor requires a recorded acknowledgement; the app never hard-blocks or pretends availability guarantees a response. | ✅ (feature) / ⬜ (ward policy on relying on it) |
| 2.7 | Patient identity verification at the bedside before the consultation (two identifiers, confirmed by the nurse with the doctor at the start of a video call). | ⬜ (procedure; no in-app identity check) / 🏥 |
| 2.8 | Doctor identity verified before account approval; only hospital-linked, verified doctors can receive cases. | ✅ (approval + locum links) |
| 2.9 | Bedside care-worker identity/roles: dedicated Nurse, CHO and CHEW roles with individual named accounts, registration verification with expiry (NMCN for nurses, CHPRBN for CHO/CHEW, mirroring doctor licence checks), least-privilege case scoping (own + named bedside cases), hospital deactivation with immediate access loss, and an append-only care-worker↔doctor case message thread. CHO supervision is aggregate counts only and grants no patient-case access. The app does not expand anyone's legal scope of practice; each role works within its registered scope and facility procedures. | ✅ (mechanism) / 🏥 (real NMCN/CHPRBN verification process) |
| 2.10 | Structured handover (e.g. SBAR: Situation, Background, Assessment, Recommendation) so critical information is not forgotten. Current case form captures complaint/vitals/reports but is not SBAR-structured. | 🟡 / ⬜ |
| 2.11 | Vital signs captured with the case and visible beside the video call. | ✅ |
| 2.12 | Follow-up ownership: every consultation that needs follow-up has a named owner and due time. (Roadmap item: follow-up tasks/reminders — not yet built; manage by ward procedure until then.) | ⬜ |
| 2.13 | Prescribing boundaries: the app has **no prescribing** function. Any medication advice in a written consultation follows hospital policy and the doctor's scope; controlled drugs are out of scope for this app. Confirm wording with clinical lead/legal. | ✅ (no feature) / 🏥 (policy) |
| 2.14 | Consultation limitations documented: a written reply must state what was assessed and any limitations (e.g. no physical examination). | 🟡 (README guidance; enforce by training/template) |
| 2.15 | Incident reporting: clinical incidents or near-misses involving the app are reported through the hospital's incident system, with a route to suspend use. | ⬜ / 🏥 |
| 2.16 | AI live translation (Hausa/Igbo/Yoruba/Pidgin → English captions during video): assistive only, never a substitute for a qualified interpreter; permanent in-call warning to verify numbers/dosages/symptoms with nurse/patient; patient consent confirmed before starting; audio/captions not stored by Care Bridge; audit records use + language only. Published WER ~19–29% on clean read speech, worse on ward audio — clinical lead must approve languages/use cases and ward procedure for acting on captions. | 🟡 (mechanism + warning) / ⬜ (clinical approval) / 🏥 |

## 3. Consent and patient rights

Framework reference (confirm with reviewer): National Health Act 2014 —
informed consent (s.23), health records (s.25), confidentiality (s.26).

| # | Item | Status |
|---|------|--------|
| 3.1 | Informed consent for the remote consultation recorded before a case is sent (method, party, timestamp). | ✅ |
| 3.2 | Patient told, in understandable language, what remote consultation means: who will see their information, that the doctor is off site, and the limitations (no hands-on examination). Consent script/form approved by clinical lead/legal. | ⬜ / 🏥 |
| 3.3 | Separate consent for video consultation recorded before video starts. | ✅ |
| 3.4 | Consent withdrawal: hospital records method/party; doctor immediately loses access to the case, reports, video, and updates; hospital retains the record and audit trail. Retention/deletion consequences of withdrawal decided with legal (§4.6). | ✅ (mechanism) / 🏥 (policy) |
| 3.5 | Minors: consent from a patient representative is required for under-18s. | ✅ |
| 3.6 | Patients who lack capacity / representatives: who may consent, and how it is evidenced, per hospital policy and legal advice. | ⬜ / 🏥 |
| 3.7 | Language and health-literacy: consent explanation available in the languages the hospital's patients use; interpreter procedure where needed. AI live translation (§2.16) helps during the call but does not replace translated consent materials or a human interpreter procedure. | 🟡 (in-call captions) / ⬜ (consent materials + interpreter procedure) |
| 3.8 | Patient rights to access their health records and request correction, with a named contact and procedure (National Health Act health-records/confidentiality provisions; NDPA data-subject rights, §4). In-app correction is append-only by the responding doctor (§5.5); patient-request handling is procedural. | 🟡 / 🏥 |
| 3.9 | No recording of video consultations by default; any recording would need separate explicit consent and policy. Confirm current behaviour in deployment. | 🟡 (no recording feature) / 🏥 |

## 4. Privacy and data protection (Nigeria Data Protection Act 2023)

Health data is sensitive personal data under the NDPA. Applicability details
below (lawful basis, DPO, registration) are **legal-review items** — confirm
with a data-protection professional against the Act and NDPC guidance.

| # | Item | Status |
|---|------|--------|
| 4.1 | Lawful basis for processing identified and documented (including the medical-care condition for sensitive data), with a privacy notice for patients and staff. | ⬜ / 🏥 |
| 4.2 | Data minimisation: only information needed for the consultation is collected and shared; availability notes and free text warn against patient details. | 🟡 (design + warnings; training needed) |
| 4.3 | No patient name, reference, complaint, or clinical details in notification emails, URLs, browser history, update markers, or logs. | ✅ (privacy-safe notifications; session-stored search) |
| 4.4 | Encryption: patient reports encrypted at rest with authenticated encryption; MFA secrets encrypted under a dedicated key; transport encryption (HTTPS/WSS) in deployment. Database/backup encryption in deployment. | 🟡 (app-level ✅; deployment ⬜) |
| 4.5 | Access control: cross-hospital isolation, current-authorization re-checks at submit/send time, revoked links and withdrawn consent cut access immediately. | ✅ |
| 4.6 | Retention and deletion policy: how long cases, reports, and audit records are kept, and how deletion/export requests are handled. **No retention period is asserted here** — set it with legal/clinical reviewers against applicable requirements. | ⬜ / 🏥 |
| 4.7 | Breach response plan: detection, containment, and notification — including the NDPA 72-hour notification to the NDPC where applicable, and informing affected patients/hospitals as required. Confirm triggers and clock with reviewer. | ⬜ / 🏥 |
| 4.8 | Data Protection Officer appointment and NDPC registration as a controller/processor of major importance: determine applicability and complete if required. | ⬜ / 🏥 |
| 4.9 | Processor contracts with every service that touches patient data (hosting, email/SMTP, video/LiveKit, scanning, and — if live translation is enabled — the speech-to-text and translation AI providers, which receive patient voice audio and transcripts: retention, training-use, sub-processors and cross-border transfer must be explicit), with confidentiality and security terms. | ⬜ / 🏥 |
| 4.10 | Hosting location and any cross-border transfer of health data assessed and documented. | ⬜ / 🏥 |
| 4.11 | Data-protection impact assessment (DPIA) or equivalent risk assessment completed before go-live, given sensitive health data at scale. Confirm requirement with reviewer. | ⬜ / 🏥 |

## 5. Professional accountability

| # | Item | Status |
|---|------|--------|
| 5.1 | Doctors: MDCN registration and a current practising licence verified before approval; licence verification expiry recorded, and expired doctors cannot be invited, accept, or respond. Existing verified doctors need real expiry dates entered. | ✅ (mechanism) / ⬜ (real dates) / 🏥 (verification process) |
| 5.2 | Doctors practise within the MDCN Code of Medical Ethics and their scope of competence; engagement terms state this, plus response expectations and documentation duties. | ⬜ / 🏥 |
| 5.3 | Nurses, CHOs and CHEWs: NMCN (nurses) / CHPRBN (CHO/CHEW) registration verified before the account can access cases; verification expiry recorded and expired care workers cannot send cases or messages; hospital staff can deactivate a care worker immediately. Doctors record their field/specialty (shown to hospitals; not itself a credential check — specialty claims should be verified with licence checks). Real registration checks against the authorised source remain an owner process. | ✅ (mechanism) / ⬜ (real dates) / 🏥 (verification process) |
| 5.4 | Facility registration/licensing current for each hospital using the app (state requirements; HEFAMAA where applicable, e.g. Lagos). Confirm per facility. | 🏥 |
| 5.5 | Audit trail: case events, urgency changes, reassignments, consent withdrawal, and owner actions are recorded; clinical corrections are append-only and require hospital re-acknowledgement — originals are never silently edited. | ✅ |
| 5.6 | Acknowledgement loop: hospital acknowledges the doctor's response (and any correction), closing the communication loop. | ✅ |
| 5.7 | Professional indemnity / malpractice cover confirmed for remote consultations for doctors and the facility. | ⬜ / 🏥 |
| 5.8 | Supervision and quality review: sample of consultations reviewed by the clinical lead; response-time and escalation metrics reviewed (§7 pilot). | ⬜ |

## 6. Security and operations

| # | Item | Status |
|---|------|--------|
| 6.1 | MFA (TOTP) available with recovery codes; decision made and communicated on mandatory rollout (`MFA_REQUIRED=1`), including shared ward devices. `MFA_SECRET_KEY` backed up securely. | 🟡 (implemented, optional by default; rollout decision ⬜) |
| 6.2 | Backups: encrypted database/report backups on a schedule, with a **tested restore**. | ⬜ |
| 6.3 | Report scanning: live ClamAV (or managed equivalent) with current definitions in deployment; unscanned reports stay blocked. | 🟡 (plumbing ✅, live engine ⬜) |
| 6.4 | Video: production LiveKit over secure `wss://` with TURN for real networks; camera/mic proven on the hospital's actual devices. | 🟡 (local proof only) |
| 6.5 | Email: SMTP configured; privacy-safe notifications actually delivered and monitored. | 🟡 (outbox ✅, delivery ⬜) |
| 6.6 | Production database: PostgreSQL with encrypted storage; shared rate limiting; HTTPS everywhere. | ⬜ |
| 6.7 | Worker uptime: the `process_tasks` worker runs continuously — escalation reminders and notifications only fire while it runs. Monitored, with alerting if it stops. | ⬜ |
| 6.8 | Monitoring and alerting for errors, downtime, and failed tasks; named person on call for the system itself. | ⬜ |
| 6.9 | Incident response plan (security and clinical): who is called, how access is revoked, how the ward is informed. Links to §4.7 breach notification. | ⬜ |
| 6.10 | Downtime fallback procedure for the ward: if the app, network, or power fails, staff know the phone/onsite fallback and it is drilled. The app must never be the only route to a doctor. | ⬜ / 🏥 |
| 6.11 | Account lifecycle: joiners/leavers process — accounts and locum links revoked promptly when staff or doctors leave. | 🟡 (revocation ✅, process ⬜) |

## 7. Go-live gate and pilot plan

**No real patient use until every 🏥 item above is closed or formally
risk-accepted in writing by hospital management with clinical and legal
advice, and the sign-off table below is complete.**

| Role | Name | Date | Signature |
|------|------|------|-----------|
| Clinical lead | | | |
| Nursing lead | | | |
| Data protection (DPO or adviser) | | | |
| Legal (Nigerian medical-lawyer) | | | |
| Hospital management | | | |
| Technical lead | | | |

**Pilot plan**

1. **Rehearsal with test data** — staff training accounts and test cases,
   full journey rehearsed (send → accept → respond → acknowledge, video, escalation,
   reassignment, consent withdrawal).
2. **Supervised pilot** — one ward, named doctors, low-risk case scope (§1.5),
   bedside team present for every consultation, downtime fallback (§6.10)
   in place, daily check-in with clinical/nursing leads.
3. **Review metrics before widening** — response times vs targets,
   escalations fired, reassignments, consent withdrawals, incidents and
   near-misses, staff/patient feedback. Decide: stop, fix and re-pilot, or
   expand scope.
4. **Ongoing** — periodic audit-trail and access reviews, licence-expiry
   checks, backup-restore tests, and checklist re-review when guidelines or
   the app change.

## 8. Open decisions for the owner

1. Nurse/CHO/CHEW roles built (§2.9, §5.3): confirm the real NMCN and CHPRBN verification processes and enter real expiry dates for verified care workers; confirm how doctor specialty claims are checked during licence verification.
2. SBAR-structured handover form (§2.10) and follow-up tasks/reminders (§2.12) — roadmap order.
3. Clinical tuning of urgency response targets with a clinician (§2.3).
4. Mandatory MFA rollout and shared-ward-device policy (§6.1).
5. Retention/deletion periods and patient access/correction procedure (§4.6, §3.8) — with legal.
6. DPO appointment and NDPC registration applicability (§4.8) — with data-protection adviser.
7. Hosting choice, location, and processor contracts (§4.9, §4.10); SMTP, ClamAV, LiveKit/TURN, PostgreSQL, backups, monitoring (§6).
8. Real licence expiry dates for existing verified doctors (§5.1).
9. WhatsApp/SMS alerts — provider, cost, and privacy assessment before any patient-adjacent messaging.
10. Pilot hospital/ward, clinical and nursing leads, and case scope for the supervised pilot (§7).

---

*Engineering status in this checklist reflects the app as built and tested
locally (see `docs/VERIFICATION.md`). It must be re-checked against the
deployed system and primary regulatory sources before go-live.*
