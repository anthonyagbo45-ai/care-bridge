"""Small consultation workflow with authorization repeated at every boundary."""

from contextlib import contextmanager

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from accounts.availability import OFF_DUTY, availability_for_doctor_id
from accounts.models import Hospital, LocumLink, User

from .models import (
    Case,
    CaseEvent,
    CaseMessage,
    NotificationOutbox,
    Response,
    ResponseCorrection,
    VideoSession,
)
from .notifications import queue_notification
from .urgency import URGENCY_RANK


class Conflict(Exception):
    """The requested workflow transition is no longer available."""


CASE_FIELDS = (
    "patient_name",
    "patient_reference",
    "age_years",
    "presenting_complaint",
    "history",
    "allergies",
    "medications",
    "systolic_bp",
    "diastolic_bp",
    "pulse_bpm",
    "respiratory_rate",
    "temperature_c",
    "spo2_percent",
    "review_mode",
    "urgency",
    "consent_method",
    "consent_party",
)
RESPONSE_FIELDS = ("assessment", "recommendations", "follow_up", "escalation")


def _actor(user_id):
    user = User.objects.select_for_update().filter(pk=user_id).first()
    if not user or not user.is_active or not user.email_verified_at:
        raise PermissionDenied
    if user.role == User.Role.DOCTOR:
        if not user.verification_current() or user.hospital_id:
            raise PermissionDenied
    elif user.role in User.BEDSIDE_ROLES:
        if not user.hospital_id or not user.registration_current():
            raise PermissionDenied
    elif user.role != User.Role.STAFF or not user.hospital_id:
        raise PermissionDenied
    return user


def _hospital(hospital_id):
    hospital = Hospital.objects.select_for_update().filter(pk=hospital_id).first()
    if not hospital or not hospital.is_approved:
        raise PermissionDenied
    return hospital


def _active_doctor(doctor_id):
    # Other participants are a fresh snapshot; never acquire a second User lock
    # after the hospital lock, which would invert the shared lock order.
    return User.objects.filter(
        Q(doctor_verification_expires_at__isnull=True)
        | Q(doctor_verification_expires_at__gt=timezone.now()),
        pk=doctor_id,
        role=User.Role.DOCTOR,
        hospital__isnull=True,
        is_active=True,
        email_verified_at__isnull=False,
        doctor_verified=True,
    ).first()


def require_case(user_id, case_id, write=False):
    """Return (fresh actor, scoped case, link), using the common lock order.

    Call within ``authorized_case`` for operations that must retain the locks.
    A standalone call is a single atomic authorization/read operation.
    ``write`` is accepted for callers that distinguish read and write intent;
    both use the same strict scope and locks.
    """
    if not connection.in_atomic_block:
        with transaction.atomic():
            return require_case(user_id, case_id, write=write)
    user = _actor(user_id)
    scope = (
        Case.objects.filter(pk=case_id)
        .values("hospital_id", "doctor_id", "created_by_id", "bedside_nurse_id")
        .first()
    )
    if not scope:
        raise PermissionDenied
    if user.role == User.Role.STAFF and user.hospital_id != scope["hospital_id"]:
        raise PermissionDenied
    if user.role in User.BEDSIDE_ROLES and (
        user.hospital_id != scope["hospital_id"]
        or user.pk not in (scope["created_by_id"], scope["bedside_nurse_id"])
    ):
        # Least privilege: a bedside care worker (nurse/CHO/CHEW) sees only
        # cases they sent or are the named bedside worker for, never the
        # facility's whole inbox. CHO supervision is aggregate-only (see
        # the CHO dashboard) and grants no patient-case access.
        raise PermissionDenied
    if user.role == User.Role.DOCTOR and user.pk != scope["doctor_id"]:
        raise PermissionDenied
    hospital = _hospital(scope["hospital_id"])
    link = (
        LocumLink.objects.select_for_update()
        .filter(
            hospital_id=hospital.pk,
            doctor_id=scope["doctor_id"],
        )
        .first()
    )
    if user.role == User.Role.DOCTOR and (
        not link or link.state != LocumLink.State.ACTIVE or not link.accepted_at
    ):
        raise PermissionDenied
    case = (
        Case.objects.select_for_update()
        .filter(
            pk=case_id,
            hospital_id=hospital.pk,
            doctor_id=scope["doctor_id"],
        )
        .first()
    )
    if not case:
        raise PermissionDenied
    if user.role == User.Role.DOCTOR and case.consent_withdrawn:
        # Withdrawal ends the doctor's access to patient details, reports and
        # video immediately. The hospital keeps its own record (below).
        raise PermissionDenied
    # Hospital records remain visible to their own team after a locum link is
    # revoked. The doctor loses access immediately at this boundary.
    case.hospital = hospital
    return user, case, link


@contextmanager
def authorized_case(user_id, case_id):
    with transaction.atomic():
        yield require_case(user_id, case_id, write=True)


@contextmanager
def authorized_list(user_id):
    with transaction.atomic():
        user = _actor(user_id)
        if user.role == User.Role.STAFF:
            hospital = _hospital(user.hospital_id)
            cases = Case.objects.filter(hospital=hospital)
        elif user.role in User.BEDSIDE_ROLES:
            hospital = _hospital(user.hospital_id)
            cases = Case.objects.filter(hospital=hospital).filter(
                Q(created_by=user) | Q(bedside_nurse=user)
            )
        else:
            cases = Case.objects.filter(
                consent_withdrawn_at__isnull=True,
                doctor=user,
                hospital__is_approved=True,
                hospital__locum_links__doctor=user,
                hospital__locum_links__state=LocumLink.State.ACTIVE,
                hospital__locum_links__accepted_at__isnull=False,
            )
        yield (
            user,
            cases.select_related("doctor", "hospital", "created_by", "bedside_nurse").order_by(
                "-created_at"
            ),
        )


def create_case(user_id, data):
    with transaction.atomic():
        user = _actor(user_id)
        if user.role not in User.HOSPITAL_ROLES:
            raise PermissionDenied
        hospital = _hospital(user.hospital_id)
        # Bedside care worker (stored in the legacy ``bedside_nurse``
        # field): the sending nurse/CHO/CHEW themselves, or a verified
        # bedside worker of this facility named by hospital staff.
        bedside_nurse = None
        if user.role in User.BEDSIDE_ROLES:
            bedside_nurse = user
        elif data.get("bedside_nurse"):
            selected_worker = data["bedside_nurse"]
            worker_id = getattr(selected_worker, "pk", selected_worker)
            bedside_nurse = User.objects.filter(
                (
                    Q(role=User.Role.NURSE, nurse_verified=True)
                    & (
                        Q(nurse_verification_expires_at__isnull=True)
                        | Q(nurse_verification_expires_at__gt=timezone.now())
                    )
                )
                | (
                    Q(role__in=User.COMMUNITY_HEALTH_ROLES, chw_verified=True)
                    & (
                        Q(chw_verification_expires_at__isnull=True)
                        | Q(chw_verification_expires_at__gt=timezone.now())
                    )
                ),
                pk=worker_id,
                hospital=hospital,
                is_active=True,
                email_verified_at__isnull=False,
            ).first()
            if not bedside_nurse:
                raise PermissionDenied
        selected = data.get("doctor")
        doctor_id = getattr(selected, "pk", selected)
        link = (
            LocumLink.objects.select_for_update()
            .filter(
                hospital=hospital,
                doctor_id=doctor_id,
                state=LocumLink.State.ACTIVE,
                accepted_at__isnull=False,
            )
            .first()
        )
        doctor = _active_doctor(doctor_id)
        if not link or not doctor:
            raise PermissionDenied
        if not data.get("consent_confirmed"):
            raise ValidationError({"consent_confirmed": "Confirm that consent has been recorded."})
        if data.get("review_mode") == Case.ReviewMode.VIDEO and not data.get("video_consent"):
            raise ValidationError(
                {"video_consent": "Confirm consent for video before requesting it."}
            )
        now = timezone.now()
        # Re-check availability at submit time: it may have changed since
        # the form was loaded. Off duty requires an explicit acknowledgement
        # but is never a hard block; busy/available/on-call/not-set need none.
        availability = availability_for_doctor_id(doctor.pk, now)
        acknowledged = bool(data.get("off_duty_acknowledged"))
        if availability.status == OFF_DUTY and not acknowledged:
            raise ValidationError(
                {
                    "off_duty_acknowledged": (
                        "This doctor is off duty. Confirm you understand they "
                        "may not respond promptly, or choose another doctor."
                    )
                }
            )
        case = Case(
            hospital=hospital,
            created_by=user,
            doctor=doctor,
            bedside_nurse=bedside_nurse,
            doctor_availability_at_send=availability.status,
            off_duty_acknowledged_at=now
            if availability.status == OFF_DUTY and acknowledged
            else None,
            assigned_at=now,
            consent_at=now,
            video_consent_at=now if data.get("video_consent") else None,
            **{field: data[field] for field in CASE_FIELDS if field in data},
        )
        case.full_clean()
        case.save()
        CaseEvent.objects.create(case=case, actor=user, event=CaseEvent.Event.CREATED)
        queue_notification(
            NotificationOutbox.Kind.NEW_CASE,
            case,
            doctor.pk,
            user.pk,
            dedupe_suffix=now.isoformat(),
        )
        return case


def perform_action(user_id, case_id, action, *, video_consent=False):
    with authorized_case(user_id, case_id) as (user, case, _link):
        doctor = user.role == User.Role.DOCTOR
        staff = user.role == User.Role.STAFF
        hospital_side = user.role in User.HOSPITAL_ROLES
        now = timezone.now()
        if action == "accept":
            if not doctor:
                raise PermissionDenied
            if case.status != Case.Status.PENDING:
                raise Conflict("This case is no longer awaiting acceptance.")
            case.status, case.accepted_at = Case.Status.IN_REVIEW, now
            # The respond clock starts now with fresh escalation stages.
            case.respond_reminder_at = None
            case.respond_escalated_at = None
            event = CaseEvent.Event.ACCEPTED
        elif action == "decline":
            if not doctor:
                raise PermissionDenied
            if case.status != Case.Status.PENDING:
                raise Conflict("This case is no longer awaiting acceptance.")
            case.status = Case.Status.DECLINED
            event = CaseEvent.Event.DECLINED
        elif action == "cancel":
            if not staff:
                raise PermissionDenied
            if case.status not in (Case.Status.PENDING, Case.Status.IN_REVIEW):
                raise Conflict("This case can no longer be cancelled.")
            if VideoSession.objects.filter(case=case, ended_at__isnull=True).exists():
                raise Conflict("End the video call before cancelling this case.")
            case.status = Case.Status.CANCELLED
            event = CaseEvent.Event.CANCELLED
        elif action == "acknowledge":
            if not hospital_side:
                raise PermissionDenied
            if (
                case.status != Case.Status.RESPONDED
                or not Response.objects.filter(case=case).exists()
            ):
                raise Conflict("There is no new consultation to acknowledge.")
            case.status, case.acknowledged_at = Case.Status.ACKNOWLEDGED, now
            ResponseCorrection.objects.filter(
                response__case=case, acknowledged_at__isnull=True
            ).update(acknowledged_at=now, acknowledged_by=user)
            event = CaseEvent.Event.ACKNOWLEDGED
        elif action == "request-video":
            if not doctor:
                raise PermissionDenied
            if case.status != Case.Status.IN_REVIEW:
                raise Conflict("Accept the case before requesting video.")
            if case.review_mode == Case.ReviewMode.VIDEO:
                raise Conflict("Video has already been requested.")
            case.review_mode = Case.ReviewMode.VIDEO
            event = CaseEvent.Event.VIDEO_REQUESTED
        elif action == "video-consent":
            if not hospital_side:
                raise PermissionDenied
            if case.consent_withdrawn:
                raise Conflict("Consent has been withdrawn for this case.")
            if case.status != Case.Status.IN_REVIEW or case.review_mode != Case.ReviewMode.VIDEO:
                raise Conflict("Video consent is not currently requested.")
            if not video_consent:
                raise ValidationError("Confirm that consent for video has been recorded.")
            if case.video_consent_at:
                raise Conflict("Video consent is already recorded.")
            case.video_consent_at = now
            event = CaseEvent.Event.VIDEO_CONSENT
        else:
            raise PermissionDenied
        case.save()
        CaseEvent.objects.create(case=case, actor=user, event=event)
        notify = {
            "accept": (NotificationOutbox.Kind.CASE_ACCEPTED, case.created_by_id),
            "decline": (NotificationOutbox.Kind.CASE_DECLINED, case.created_by_id),
            "cancel": (NotificationOutbox.Kind.CASE_CANCELLED, case.doctor_id),
            "request-video": (NotificationOutbox.Kind.VIDEO_REQUESTED, case.created_by_id),
            "video-consent": (NotificationOutbox.Kind.VIDEO_CONSENT, case.doctor_id),
        }.get(action)
        if notify:
            queue_notification(notify[0], case, notify[1], user.pk)
        return case


def finalize_response(user_id, case_id, data):
    with authorized_case(user_id, case_id) as (user, case, _link):
        if user.role != User.Role.DOCTOR:
            raise PermissionDenied
        if case.status != Case.Status.IN_REVIEW or Response.objects.filter(case=case).exists():
            raise Conflict("A final response cannot be added in the current case state.")
        if case.consent_withdrawn:
            raise Conflict("Consent has been withdrawn for this case.")
        if not case.consent_at or (
            case.age_years < 18 and case.consent_party != Case.ConsentParty.REPRESENTATIVE
        ):
            raise Conflict("Recorded consent is required before responding.")
        if not data.get("attestation"):
            raise ValidationError(
                {"attestation": "Confirm that this is your final written consultation."}
            )
        if not user.check_password(data.get("current_password", "")):
            raise ValidationError({"current_password": "The current password was not accepted."})
        if (
            VideoSession.objects.filter(case=case)
            .filter(Q(ended_at__isnull=True) | ~Q(cleanup_state=VideoSession.CleanupState.DONE))
            .exists()
        ):
            raise Conflict("End the active video call before confirming the written consultation.")
        response = Response(
            case=case, doctor=user, **{field: data.get(field, "") for field in RESPONSE_FIELDS}
        )
        response.full_clean()
        response.save()
        case.status = Case.Status.RESPONDED
        case.save(update_fields=["status", "updated_at"])
        CaseEvent.objects.create(case=case, actor=user, event=CaseEvent.Event.RESPONSE_ADDED)
        queue_notification(
            NotificationOutbox.Kind.RESPONSE_READY, case, case.created_by_id, user.pk
        )
        return response


def add_correction(user_id, case_id, data):
    """Append a correction to the doctor's own final response.

    The original response is never edited. A correction returns the case to
    RESPONDED so the hospital must acknowledge the corrected record, even if
    it had already acknowledged the original.
    """
    with authorized_case(user_id, case_id) as (user, case, _link):
        if user.role != User.Role.DOCTOR:
            raise PermissionDenied
        response = Response.objects.filter(case=case).first()
        if (
            not response
            or response.doctor_id != user.pk
            or case.status not in (Case.Status.RESPONDED, Case.Status.ACKNOWLEDGED)
        ):
            raise Conflict("A correction cannot be added in the current case state.")
        if case.consent_withdrawn:
            raise Conflict("Consent has been withdrawn for this case.")
        if not data.get("attestation"):
            raise ValidationError(
                {"attestation": "Confirm that this correction is accurate and complete."}
            )
        if not user.check_password(data.get("current_password", "")):
            raise ValidationError({"current_password": "The current password was not accepted."})
        correction = ResponseCorrection(
            response=response,
            doctor=user,
            reason=data.get("reason", ""),
            correction=data.get("correction", ""),
        )
        correction.full_clean()
        correction.save()
        case.status = Case.Status.RESPONDED
        case.acknowledged_at = None
        case.save(update_fields=["status", "acknowledged_at", "updated_at"])
        CaseEvent.objects.create(case=case, actor=user, event=CaseEvent.Event.CORRECTION_ADDED)
        queue_notification(
            NotificationOutbox.Kind.CORRECTION_ADDED,
            case,
            case.created_by_id,
            user.pk,
            dedupe_suffix=str(correction.pk),
        )
        return correction


def withdraw_consent(user_id, case_id, data):
    """Record consent withdrawal and end further sharing with the doctor.

    Conservative semantics: the hospital keeps its record (including any
    response already given) and may still acknowledge or cancel it, but the
    doctor immediately loses access to the case, reports and video, uploads
    and video consent are blocked, and any active video session is ended
    locally for provider cleanup by the worker. Withdrawal is recorded once
    and cannot be undone in the app; re-consent needs a new case.
    """
    with authorized_case(user_id, case_id) as (user, case, _link):
        if user.role not in User.HOSPITAL_ROLES:
            raise PermissionDenied
        if case.consent_withdrawn:
            raise Conflict("Consent withdrawal has already been recorded for this case.")
        if not data.get("confirmed"):
            raise ValidationError(
                {"confirmed": "Confirm that the patient or representative withdrew consent."}
            )
        method = data.get("method", "")
        party = data.get("party", "")
        if method not in Case.ConsentMethod.values or party not in Case.ConsentParty.values:
            raise ValidationError("Record how, and by whom, consent was withdrawn.")
        if case.age_years < 18 and party != Case.ConsentParty.REPRESENTATIVE:
            raise ValidationError(
                {"party": "Record withdrawal by a patient representative for a patient under 18."}
            )
        now = timezone.now()
        case.consent_withdrawn_at = now
        case.consent_withdrawal_method = method
        case.consent_withdrawal_party = party
        case.consent_withdrawal_note = (data.get("note") or "")[:2000]
        case.consent_withdrawn_by = user
        case.save(
            update_fields=[
                "consent_withdrawn_at",
                "consent_withdrawal_method",
                "consent_withdrawal_party",
                "consent_withdrawal_note",
                "consent_withdrawn_by",
                "updated_at",
            ]
        )
        active = VideoSession.objects.select_for_update().filter(case=case, ended_at__isnull=True)
        for session in active:
            session.ended_at = now
            session.cleanup_state = VideoSession.CleanupState.PENDING
            session.version += 1
            session.save(update_fields=["ended_at", "cleanup_state", "version"])
            CaseEvent.objects.create(case=case, actor=user, event=CaseEvent.Event.VIDEO_ENDED)
        CaseEvent.objects.create(case=case, actor=user, event=CaseEvent.Event.CONSENT_WITHDRAWN)
        queue_notification(NotificationOutbox.Kind.CONSENT_WITHDRAWN, case, case.doctor_id, user.pk)
        return case


def change_urgency(user_id, case_id, urgency):
    """Hospital staff raise or lower urgency on a waiting case.

    Both directions are allowed and audited; the doctor is notified.
    Timers always recompute from the original assignment/acceptance
    timestamps. Raising urgency resets the current phase's escalation
    stages so the tighter target can remind/escalate afresh; lowering
    keeps markers so stages never repeat. Doctors cannot change urgency.
    """
    with authorized_case(user_id, case_id) as (user, case, _link):
        if user.role != User.Role.STAFF:
            raise PermissionDenied
        if urgency not in Case.Urgency.values:
            raise ValidationError({"urgency": "Choose a valid urgency level."})
        if case.consent_withdrawn:
            raise Conflict("Consent has been withdrawn for this case.")
        if case.status not in (Case.Status.PENDING, Case.Status.IN_REVIEW):
            raise Conflict("Urgency can only change while the case is waiting.")
        if urgency == case.urgency:
            raise ValidationError({"urgency": "The case already has this urgency."})
        raised = URGENCY_RANK[urgency] > URGENCY_RANK[case.urgency]
        case.urgency = urgency
        update_fields = ["urgency", "updated_at"]
        if raised:
            if case.status == Case.Status.PENDING:
                case.accept_reminder_at = None
                case.accept_escalated_at = None
                update_fields += ["accept_reminder_at", "accept_escalated_at"]
            else:
                case.respond_reminder_at = None
                case.respond_escalated_at = None
                update_fields += ["respond_reminder_at", "respond_escalated_at"]
        case.save(update_fields=update_fields)
        CaseEvent.objects.create(case=case, actor=user, event=CaseEvent.Event.URGENCY_CHANGED)
        queue_notification(
            NotificationOutbox.Kind.URGENCY_CHANGED,
            case,
            case.doctor_id,
            user.pk,
            dedupe_suffix=f"{timezone.now().isoformat()}:{urgency}",
        )
        return case


def reassign_case(user_id, case_id, data):
    """Move a pending (or declined) case to another linked doctor.

    The previous doctor loses access immediately and gets a generic
    notice; the new doctor gets the new-case notification; timers and
    escalation stages reset for the new assignment epoch. Declined cases
    revive to PENDING. Consent-withdrawn cases cannot be reassigned.
    Locks are taken in the shared order: actor, hospital, both locum
    links (by doctor id), then the case.
    """
    with transaction.atomic():
        user = _actor(user_id)
        if user.role != User.Role.STAFF:
            raise PermissionDenied
        scope = Case.objects.filter(pk=case_id).values("hospital_id", "doctor_id").first()
        if not scope or user.hospital_id != scope["hospital_id"]:
            raise PermissionDenied
        hospital = _hospital(scope["hospital_id"])
        selected = data.get("doctor")
        new_doctor_id = getattr(selected, "pk", selected)
        try:
            new_doctor_id = int(new_doctor_id)
        except (TypeError, ValueError):
            raise PermissionDenied from None
        if new_doctor_id == scope["doctor_id"]:
            raise ValidationError({"doctor": "Choose a different doctor to reassign to."})
        links = {
            link.doctor_id: link
            for link in LocumLink.objects.select_for_update()
            .filter(hospital=hospital, doctor_id__in=[scope["doctor_id"], new_doctor_id])
            .order_by("doctor_id")
        }
        new_link = links.get(new_doctor_id)
        new_doctor = _active_doctor(new_doctor_id)
        if (
            not new_link
            or new_link.state != LocumLink.State.ACTIVE
            or not new_link.accepted_at
            or not new_doctor
        ):
            raise PermissionDenied
        case = (
            Case.objects.select_for_update()
            .filter(pk=case_id, hospital_id=hospital.pk, doctor_id=scope["doctor_id"])
            .first()
        )
        if not case:
            raise PermissionDenied
        if case.consent_withdrawn:
            raise Conflict("Consent has been withdrawn for this case.")
        if case.status not in (Case.Status.PENDING, Case.Status.DECLINED):
            raise Conflict("Only a case awaiting acceptance can be reassigned.")
        now = timezone.now()
        availability = availability_for_doctor_id(new_doctor.pk, now)
        acknowledged = bool(data.get("off_duty_acknowledged"))
        if availability.status == OFF_DUTY and not acknowledged:
            raise ValidationError(
                {
                    "off_duty_acknowledged": (
                        "This doctor is off duty. Confirm you understand they "
                        "may not respond promptly, or choose another doctor."
                    )
                }
            )
        previous_doctor_id = case.doctor_id
        case.doctor = new_doctor
        case.status = Case.Status.PENDING
        case.assigned_at = now
        case.accepted_at = None
        case.accept_reminder_at = None
        case.accept_escalated_at = None
        case.respond_reminder_at = None
        case.respond_escalated_at = None
        case.doctor_availability_at_send = availability.status
        case.off_duty_acknowledged_at = (
            now if availability.status == OFF_DUTY and acknowledged else None
        )
        case.save(
            update_fields=[
                "doctor",
                "status",
                "assigned_at",
                "accepted_at",
                "accept_reminder_at",
                "accept_escalated_at",
                "respond_reminder_at",
                "respond_escalated_at",
                "doctor_availability_at_send",
                "off_duty_acknowledged_at",
                "updated_at",
            ]
        )
        CaseEvent.objects.create(case=case, actor=user, event=CaseEvent.Event.REASSIGNED)
        queue_notification(
            NotificationOutbox.Kind.CASE_REASSIGNED,
            case,
            previous_doctor_id,
            user.pk,
            dedupe_suffix=now.isoformat(),
        )
        queue_notification(
            NotificationOutbox.Kind.NEW_CASE,
            case,
            new_doctor.pk,
            user.pk,
            dedupe_suffix=now.isoformat(),
        )
        return case


def send_message(user_id, case_id, body):
    """Append a message to the case thread and notify the other side.

    Hospital side (bedside care worker / staff) messages notify the doctor;
    doctor messages notify the case creator and the named bedside worker.
    Emails carry no message content or patient details. Messaging ends
    with consent withdrawal, cancellation or decline; the thread stays
    readable to the hospital as part of its record.
    """
    body = (body or "").strip()
    if not body:
        raise ValidationError({"body": "Write a message first."})
    if len(body) > 2000:
        raise ValidationError({"body": "Messages are limited to 2,000 characters."})
    with authorized_case(user_id, case_id) as (user, case, _link):
        if case.consent_withdrawn:
            raise Conflict("Consent has been withdrawn for this case.")
        if case.status in (Case.Status.CANCELLED, Case.Status.DECLINED):
            raise Conflict("Messaging is closed for this case.")
        message = CaseMessage(case=case, author=user, author_role=user.role, body=body)
        message.full_clean()
        message.save()
        CaseEvent.objects.create(case=case, actor=user, event=CaseEvent.Event.MESSAGE_SENT)
        if user.role == User.Role.DOCTOR:
            recipients = {case.created_by_id, case.bedside_nurse_id}
        else:
            recipients = {case.doctor_id}
        for recipient_id in recipients:
            if recipient_id:
                queue_notification(
                    NotificationOutbox.Kind.CASE_MESSAGE,
                    case,
                    recipient_id,
                    user.pk,
                    dedupe_suffix=str(message.pk),
                )
        return message
