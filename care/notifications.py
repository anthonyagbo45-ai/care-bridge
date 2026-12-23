"""Privacy-safe email notifications via a transactional outbox.

``queue_notification`` runs inside the same database transaction as the
case event that triggered it, so a notification is never lost when SMTP is
down and never queued for a rolled-back event. The ``process_tasks``
worker drains the outbox; there is no send-on-commit path, which keeps
delivery semantics simple and auditable.

Emails contain no patient or clinical details — only a generic line and a
sign-in link (the case UUID path, or the inbox for withdrawal/cancellation
notices where the doctor no longer has case access). Account-event emails
(doctor invitation, hospital transfer) name only the hospital and the
people involved, never a patient. Delivery is
at-least-once: a crash after the mail server accepts a message but before
the row is marked sent can produce one duplicate after the claim lease
expires. The dedupe key prevents duplicate queueing, not that final
transport ambiguity, which SMTP cannot eliminate.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from accounts.models import HospitalTransferRequest, LocumLink, User

from .models import Case, NotificationOutbox

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
# While a send is in flight the row is leased so another worker (or a
# crash-retry) cannot immediately resend it.
CLAIM_LEASE = timedelta(minutes=10)

Kind = NotificationOutbox.Kind

# kind -> (subject, generic body line, link target: "case" or "inbox")
CONTENT = {
    Kind.NEW_CASE: (
        "Care Bridge: new case awaiting review",
        "A new case is awaiting your review.",
        "case",
    ),
    Kind.CASE_ACCEPTED: (
        "Care Bridge: case accepted",
        "The doctor has accepted a case you sent.",
        "case",
    ),
    Kind.CASE_DECLINED: (
        "Care Bridge: case declined",
        "The doctor has declined a case you sent.",
        "case",
    ),
    Kind.RESPONSE_READY: (
        "Care Bridge: consultation ready",
        "A written consultation is ready for you to read and acknowledge.",
        "case",
    ),
    Kind.CORRECTION_ADDED: (
        "Care Bridge: consultation correction added",
        "The doctor has added a correction to a consultation. "
        "Please read it and acknowledge the corrected record.",
        "case",
    ),
    Kind.CONSENT_WITHDRAWN: (
        "Care Bridge: case withdrawn",
        "A case assigned to you has been withdrawn and is no longer available.",
        "inbox",
    ),
    Kind.CASE_CANCELLED: (
        "Care Bridge: case cancelled",
        "A case assigned to you has been cancelled by the hospital.",
        "inbox",
    ),
    Kind.VIDEO_REQUESTED: (
        "Care Bridge: video requested",
        "The doctor has requested a video consultation for a case you sent. "
        "Please sign in to record video consent if the patient agrees.",
        "case",
    ),
    Kind.VIDEO_CONSENT: (
        "Care Bridge: video consent recorded",
        "Video consent has been recorded for a case you are reviewing. "
        "You can start the video call from the case page.",
        "case",
    ),
    Kind.URGENCY_CHANGED: (
        "Care Bridge: case urgency changed",
        "The hospital has changed the urgency of a case assigned to you. "
        "Please sign in to review it.",
        "case",
    ),
    Kind.CASE_REASSIGNED: (
        "Care Bridge: case reassigned",
        "A case assigned to you has been reassigned to another doctor "
        "and is no longer available to you.",
        "inbox",
    ),
    Kind.ACCEPT_REMINDER: (
        "Care Bridge: case awaiting acceptance",
        "A case assigned to you is past its acceptance target and is "
        "still awaiting your acceptance.",
        "case",
    ),
    Kind.RESPOND_REMINDER: (
        "Care Bridge: consultation response overdue",
        "A case you accepted is past its response target. "
        "Please sign in to complete your consultation.",
        "case",
    ),
    Kind.ACCEPT_ESCALATED: (
        "Care Bridge: case acceptance escalated",
        "A case is well past its acceptance target and has been escalated. "
        "Please sign in to review it now.",
        "case",
    ),
    Kind.RESPOND_ESCALATED: (
        "Care Bridge: consultation response escalated",
        "A case is well past its response target and has been escalated. "
        "Please sign in to review it now.",
        "case",
    ),
    Kind.CASE_MESSAGE: (
        "Care Bridge: new case message",
        "There is a new message on a case. Please sign in to read and reply.",
        "case",
    ),
}

# Generic notices that must still reach the doctor even though the event
# itself ended their case access.
_ACCESS_ENDED_KINDS = {Kind.CONSENT_WITHDRAWN, Kind.CASE_CANCELLED, Kind.CASE_REASSIGNED}
_DOCTOR_KINDS = {
    Kind.NEW_CASE,
    Kind.VIDEO_CONSENT,
    Kind.URGENCY_CHANGED,
    Kind.ACCEPT_REMINDER,
    Kind.RESPOND_REMINDER,
    Kind.ACCEPT_ESCALATED,
    Kind.RESPOND_ESCALATED,
}
# Escalation notices also go to the hospital case creator.
_ESCALATED_KINDS = {Kind.ACCEPT_ESCALATED, Kind.RESPOND_ESCALATED}
# The urgency level is not patient-identifying, so it may be included to
# help the recipient prioritise. No name, reference or clinical detail is.
_URGENCY_IN_EMAIL_KINDS = {
    Kind.NEW_CASE,
    Kind.URGENCY_CHANGED,
    Kind.ACCEPT_REMINDER,
    Kind.RESPOND_REMINDER,
    Kind.ACCEPT_ESCALATED,
    Kind.RESPOND_ESCALATED,
}
_STAFF_KINDS = {
    Kind.CASE_ACCEPTED,
    Kind.CASE_DECLINED,
    Kind.RESPONSE_READY,
    Kind.CORRECTION_ADDED,
    Kind.VIDEO_REQUESTED,
}


def notifications_enabled():
    return bool(getattr(settings, "NOTIFICATIONS_ENABLED", True))


def queue_notification(
    kind,
    case,
    recipient_id,
    actor_id,
    dedupe_suffix="",
    locum_link=None,
    transfer_request=None,
):
    """Queue one notification inside the caller's transaction.

    Returns the outbox row, or None when notifications are disabled, the
    recipient is the actor, or the recipient is inactive, unverified or
    has turned notifications off. Hospital events go to the case creator
    only (not every staff member) to avoid inbox spam. Account events pass
    ``case=None`` with ``locum_link`` or ``transfer_request`` instead.
    """
    if not notifications_enabled() or recipient_id is None or recipient_id == actor_id:
        return None
    recipient = (
        User.objects.filter(pk=recipient_id)
        .values("is_active", "email_verified_at", "email_notifications_enabled")
        .first()
    )
    if (
        not recipient
        or not recipient["is_active"]
        or not recipient["email_verified_at"]
        or not recipient["email_notifications_enabled"]
    ):
        return None
    if kind == Kind.NEW_CASE and not dedupe_suffix and getattr(case, "assigned_at", None):
        # One new-case notice per assignment epoch: reassignment (even back
        # to a previous doctor) queues afresh, duplicates do not.
        dedupe_suffix = case.assigned_at.isoformat()
    reference = case or locum_link or transfer_request
    dedupe_key = f"{kind}:{reference.pk}:{recipient_id}"
    if dedupe_suffix:
        dedupe_key = f"{dedupe_key}:{dedupe_suffix}"
    row, _created = NotificationOutbox.objects.get_or_create(
        dedupe_key=dedupe_key,
        defaults={
            "kind": kind,
            "recipient_id": recipient_id,
            "case": case,
            "locum_link": locum_link,
            "transfer_request": transfer_request,
            "next_attempt_at": timezone.now(),
        },
    )
    return row


def queue_doctor_invitation(link, actor_id):
    """Queue the invitation email for a (re-)invited doctor.

    Each invitation epoch queues afresh (dedupe suffix is the queueing
    instant), and any still-unsent notice from a previous epoch is
    superseded so the doctor never receives two invitation emails for
    what is now one pending invitation. Runs in the caller's transaction.
    """
    NotificationOutbox.objects.filter(
        kind=Kind.DOCTOR_INVITED,
        locum_link=link,
        state=NotificationOutbox.State.PENDING,
    ).update(state=NotificationOutbox.State.SKIPPED)
    return queue_notification(
        Kind.DOCTOR_INVITED,
        None,
        link.doctor_id,
        actor_id,
        dedupe_suffix=timezone.now().isoformat(),
        locum_link=link,
    )


def queue_transfer_requested(transfer, actor_id):
    """Tell the destination hospital's team someone asks to join them."""
    staff_ids = User.objects.filter(
        role=User.Role.STAFF, hospital_id=transfer.to_hospital_id
    ).values_list("pk", flat=True)
    return [
        queue_notification(
            Kind.TRANSFER_REQUESTED,
            None,
            staff_id,
            actor_id,
            transfer_request=transfer,
        )
        for staff_id in staff_ids
    ]


def queue_transfer_decision(transfer, actor_id):
    """Tell the requesting user whether their hospital change was approved."""
    kind = (
        Kind.TRANSFER_APPROVED
        if transfer.state == HospitalTransferRequest.State.APPROVED
        else Kind.TRANSFER_REJECTED
    )
    return queue_notification(kind, None, transfer.user_id, actor_id, transfer_request=transfer)


def _recipient_still_authorized(row):
    """Re-check authorization at send time; stale notices are skipped."""
    recipient = User.objects.filter(pk=row.recipient_id).first()
    if (
        not recipient
        or not recipient.is_active
        or not recipient.email_verified_at
        or not recipient.email_notifications_enabled
    ):
        return None
    if row.kind in _ACCESS_ENDED_KINDS:
        # Generic withdrawal/cancellation notices still send: the doctor
        # needs to know not to expect the case, and the email has no
        # patient details and links only to the inbox.
        if recipient.role != User.Role.DOCTOR:
            return None
        if row.kind == Kind.CASE_REASSIGNED and row.case_id:
            current_doctor_id = (
                Case.objects.filter(pk=row.case_id).values_list("doctor_id", flat=True).first()
            )
            if current_doctor_id == recipient.pk:
                # Reassigned back to this doctor; the notice is stale.
                return None
        return recipient
    if row.kind == Kind.DOCTOR_INVITED:
        # Only while this invitation is still awaiting the doctor: once
        # accepted, declined or revoked the email would be stale.
        link = LocumLink.objects.select_related("hospital").filter(pk=row.locum_link_id).first()
        if (
            not link
            or link.state != LocumLink.State.PENDING
            or link.doctor_id != recipient.pk
            or not link.hospital.is_approved
            or recipient.role != User.Role.DOCTOR
            or recipient.hospital_id is not None
            or not recipient.verification_current()
        ):
            return None
        return recipient
    if row.kind in (
        Kind.TRANSFER_REQUESTED,
        Kind.TRANSFER_APPROVED,
        Kind.TRANSFER_REJECTED,
    ):
        transfer = (
            HospitalTransferRequest.objects.select_related("to_hospital", "user")
            .filter(pk=row.transfer_request_id)
            .first()
        )
        if not transfer or not transfer.to_hospital.is_approved:
            return None
        if row.kind == Kind.TRANSFER_REQUESTED:
            # Destination team only, and only while still undecided.
            if transfer.state != HospitalTransferRequest.State.PENDING:
                return None
            if (
                recipient.role != User.Role.STAFF
                or recipient.hospital_id != transfer.to_hospital_id
            ):
                return None
            return recipient
        # Decision notices go to the mover, matching the recorded outcome.
        expected = (
            HospitalTransferRequest.State.APPROVED
            if row.kind == Kind.TRANSFER_APPROVED
            else HospitalTransferRequest.State.REJECTED
        )
        if transfer.state != expected or recipient.pk != transfer.user_id:
            return None
        if row.kind == Kind.TRANSFER_APPROVED and (
            recipient.hospital_id != transfer.to_hospital_id
        ):
            return None
        return recipient
    case = Case.objects.select_related("hospital").filter(pk=row.case_id).first()
    if not case or not case.hospital.is_approved:
        return None
    if row.kind in _ESCALATED_KINDS and recipient.role in User.HOSPITAL_ROLES:
        # Hospital side of an escalation: case creator, still waiting,
        # consent not withdrawn.
        if recipient.hospital_id != case.hospital_id or recipient.pk != case.created_by_id:
            return None
        if recipient.role in User.BEDSIDE_ROLES and not recipient.registration_current():
            return None
        if case.consent_withdrawn:
            return None
        expected = (
            Case.Status.PENDING if row.kind == Kind.ACCEPT_ESCALATED else Case.Status.IN_REVIEW
        )
        if case.status != expected:
            return None
        return recipient
    if row.kind in _DOCTOR_KINDS:
        if recipient.pk != case.doctor_id or not recipient.verification_current():
            return None
        if case.consent_withdrawn:
            return None
        link_active = LocumLink.objects.filter(
            hospital_id=case.hospital_id,
            doctor_id=recipient.pk,
            state=LocumLink.State.ACTIVE,
            accepted_at__isnull=False,
        ).exists()
        if not link_active:
            return None
        if row.kind == Kind.NEW_CASE and case.status != Case.Status.PENDING:
            return None
        if row.kind == Kind.VIDEO_CONSENT and (
            case.status != Case.Status.IN_REVIEW
            or case.review_mode != Case.ReviewMode.VIDEO
            or not case.video_consent_at
        ):
            return None
        if row.kind in (Kind.ACCEPT_REMINDER, Kind.ACCEPT_ESCALATED) and (
            case.status != Case.Status.PENDING
        ):
            return None
        if row.kind in (Kind.RESPOND_REMINDER, Kind.RESPOND_ESCALATED) and (
            case.status != Case.Status.IN_REVIEW
        ):
            return None
        if row.kind == Kind.URGENCY_CHANGED and case.status not in (
            Case.Status.PENDING,
            Case.Status.IN_REVIEW,
        ):
            return None
        return recipient
    if row.kind in _STAFF_KINDS:
        if recipient.role not in User.HOSPITAL_ROLES or recipient.hospital_id != case.hospital_id:
            return None
        if recipient.role in User.BEDSIDE_ROLES and (
            not recipient.registration_current()
            or recipient.pk not in (case.created_by_id, case.bedside_nurse_id)
        ):
            return None
        status = case.status
        if row.kind == Kind.CASE_ACCEPTED and status not in (
            Case.Status.IN_REVIEW,
            Case.Status.RESPONDED,
            Case.Status.ACKNOWLEDGED,
        ):
            return None
        if row.kind == Kind.CASE_DECLINED and status != Case.Status.DECLINED:
            return None
        if row.kind in (Kind.RESPONSE_READY, Kind.CORRECTION_ADDED) and status not in (
            Case.Status.RESPONDED,
            Case.Status.ACKNOWLEDGED,
        ):
            return None
        if row.kind == Kind.VIDEO_REQUESTED and (
            status != Case.Status.IN_REVIEW
            or case.review_mode != Case.ReviewMode.VIDEO
            or case.video_consent_at
            or case.consent_withdrawn
        ):
            return None
        return recipient
    if row.kind == Kind.CASE_MESSAGE:
        if case.consent_withdrawn or case.status in (
            Case.Status.CANCELLED,
            Case.Status.DECLINED,
        ):
            return None
        if recipient.role == User.Role.DOCTOR:
            if recipient.pk != case.doctor_id or not recipient.verification_current():
                return None
            link_active = LocumLink.objects.filter(
                hospital_id=case.hospital_id,
                doctor_id=recipient.pk,
                state=LocumLink.State.ACTIVE,
                accepted_at__isnull=False,
            ).exists()
            return recipient if link_active else None
        if recipient.role in User.HOSPITAL_ROLES and recipient.hospital_id == case.hospital_id:
            if recipient.role in User.BEDSIDE_ROLES and (
                not recipient.registration_current()
                or recipient.pk not in (case.created_by_id, case.bedside_nurse_id)
            ):
                return None
            return recipient
        return None
    return None


def _account_email_content(row):
    """Invitation/transfer emails: hospital and people only, no patients."""
    opt_out = "\n\nYou can turn these notifications off under Account security after signing in."
    if row.kind == Kind.DOCTOR_INVITED:
        link = LocumLink.objects.select_related("hospital").get(pk=row.locum_link_id)
        subject = f"Care Bridge: {link.hospital.name} invites you to connect"
        body = (
            f"{link.hospital.name} has invited you to connect with them "
            "on Care Bridge, so their team can send you cases and consult "
            "with you when you are not on site.\n\n"
            "Sign in to Care Bridge and open Hospitals to accept or "
            f"decline the invitation:\n{settings.SITE_URL}{reverse('accounts:links')}"
            f"{opt_out}"
        )
        return subject, body
    transfer = HospitalTransferRequest.objects.select_related("to_hospital", "user").get(
        pk=row.transfer_request_id
    )
    hospital_name = transfer.to_hospital.name
    if row.kind == Kind.TRANSFER_REQUESTED:
        mover = transfer.user
        name = mover.first_name or "A care worker"
        subject = f"Care Bridge: hospital change request for {hospital_name}"
        body = (
            f"{name} ({mover.get_role_display()}) has asked to change "
            f"their hospital to {hospital_name} on Care Bridge.\n\n"
            "Sign in and open Care team to approve or not approve the "
            f"move:\n{settings.SITE_URL}{reverse('accounts:care-team')}"
            f"{opt_out}"
        )
        return subject, body
    if row.kind == Kind.TRANSFER_APPROVED:
        subject = f"Care Bridge: your move to {hospital_name} is approved"
        line = f"Your hospital change is approved. You are now with {hospital_name} on Care Bridge."
    else:
        subject = "Care Bridge: your hospital change was not approved"
        line = (
            f"Your request to change to {hospital_name} was not approved. "
            "You remain with your current hospital. You can ask again "
            "from Account security."
        )
    body = (
        f"{line}\n\nSign in to Care Bridge:\n"
        f"{settings.SITE_URL}{reverse('care:case-list')}{opt_out}"
    )
    return subject, body


def _email_content(row):
    if row.kind in (
        Kind.DOCTOR_INVITED,
        Kind.TRANSFER_REQUESTED,
        Kind.TRANSFER_APPROVED,
        Kind.TRANSFER_REJECTED,
    ):
        return _account_email_content(row)
    subject, line, target = CONTENT[row.kind]
    if row.kind in _URGENCY_IN_EMAIL_KINDS and row.case_id:
        urgency = Case.objects.filter(pk=row.case_id).values_list("urgency", flat=True).first()
        if urgency:
            line = f"{line} Urgency: {Case.Urgency(urgency).label}."
    if target == "case" and row.case_id:
        path = reverse("care:case-detail", args=[row.case_id])
    else:
        path = reverse("care:case-list")
    url = f"{settings.SITE_URL}{path}"
    body = (
        f"{line}\n\n"
        f"Sign in to Care Bridge to view it:\n{url}\n\n"
        "For patient privacy, this email contains no patient details. "
        "Please do not forward it.\n\n"
        "You can turn these notifications off under Account security "
        "after signing in."
    )
    return subject, body


def _backoff(attempts):
    # 1, 2, 4, 8 minutes... capped at an hour.
    return timedelta(seconds=min(60 * (2 ** (attempts - 1)), 3600))


def send_pending(limit=10):
    """Drain due outbox rows; return counts only, never clinical metadata."""
    counts = {"checked": 0, "sent": 0, "skipped": 0, "retry": 0, "failed": 0}
    if not notifications_enabled():
        return counts
    now = timezone.now()
    ids = list(
        NotificationOutbox.objects.filter(
            state=NotificationOutbox.State.PENDING, next_attempt_at__lte=now
        )
        .order_by(F("last_attempt_at").asc(nulls_first=True), "created_at", "pk")
        .values_list("pk", flat=True)[: max(0, min(int(limit), 100))]
    )
    for row_id in ids:
        with transaction.atomic():
            row = NotificationOutbox.objects.select_for_update().filter(pk=row_id).first()
            if (
                not row
                or row.state != NotificationOutbox.State.PENDING
                or (row.next_attempt_at and row.next_attempt_at > timezone.now())
            ):
                continue
            counts["checked"] += 1
            recipient = _recipient_still_authorized(row)
            if recipient is None:
                row.state = NotificationOutbox.State.SKIPPED
                row.save(update_fields=["state"])
                counts["skipped"] += 1
                continue
            # Claim before SMTP I/O: lease the row and count the attempt so
            # a crash cannot cause an immediate duplicate resend.
            row.attempts += 1
            row.last_attempt_at = timezone.now()
            row.next_attempt_at = row.last_attempt_at + CLAIM_LEASE
            row.save(update_fields=["attempts", "last_attempt_at", "next_attempt_at"])
            subject, body = _email_content(row)
            recipient_email = recipient.email
            attempts = row.attempts
        # SMTP I/O must not hold the row lock.
        try:
            sent = send_mail(
                subject,
                body,
                settings.DEFAULT_FROM_EMAIL,
                [recipient_email],
                fail_silently=False,
            )
            if sent != 1:
                raise OSError("Mail backend did not accept the message.")
        except Exception as exc:  # noqa: BLE001 - record class only, retry later
            logger.warning("Notification delivery unavailable (%s).", type(exc).__name__)
            with transaction.atomic():
                current = NotificationOutbox.objects.select_for_update().filter(pk=row_id).first()
                if not current or current.state != NotificationOutbox.State.PENDING:
                    continue
                current.last_error = type(exc).__name__[:100]
                if attempts >= MAX_ATTEMPTS:
                    current.state = NotificationOutbox.State.FAILED
                    counts["failed"] += 1
                else:
                    current.next_attempt_at = timezone.now() + _backoff(attempts)
                    counts["retry"] += 1
                current.save(update_fields=["state", "next_attempt_at", "last_error"])
            continue
        with transaction.atomic():
            current = NotificationOutbox.objects.select_for_update().filter(pk=row_id).first()
            if not current or current.state != NotificationOutbox.State.PENDING:
                continue
            current.state = NotificationOutbox.State.SENT
            current.sent_at = timezone.now()
            current.last_error = ""
            current.save(update_fields=["state", "sent_at", "last_error"])
            counts["sent"] += 1
    return counts
