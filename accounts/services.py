"""Account and employment-link gates, always evaluated against current records."""

from contextlib import contextmanager

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from care.notifications import (
    queue_doctor_invitation,
    queue_transfer_decision,
    queue_transfer_requested,
)

from .models import Hospital, HospitalTransferRequest, LocumLink, User


def _eligible_current(user, hospital=None):
    if not user or not user.is_active or not user.email_verified_at:
        return False
    if user.role == User.Role.DOCTOR:
        return user.verification_current() and user.hospital_id is None
    if user.role in User.HOSPITAL_ROLES and user.hospital_id:
        if hospital is None or hospital.pk != user.hospital_id:
            hospital = Hospital.objects.filter(pk=user.hospital_id).first()
        if not hospital or not hospital.is_approved:
            return False
        # Bedside care workers additionally need current registration
        # verification (NMCN for nurses, CHPRBN for CHO/CHEW), mirroring
        # the doctor licence gate.
        if user.role in User.BEDSIDE_ROLES:
            return user.registration_current()
        return True
    return False


def eligible(user):
    """Return current eligibility, without trusting a session/model snapshot."""
    user_id = getattr(user, "pk", None)
    if not user_id:
        return False
    current = User.objects.filter(pk=user_id).first()
    return _eligible_current(current)


def active_links():
    """Current relationship queryset, also used by bounded background workers."""
    return LocumLink.objects.filter(
        Q(doctor__doctor_verification_expires_at__isnull=True)
        | Q(doctor__doctor_verification_expires_at__gt=timezone.now()),
        hospital__is_approved=True,
        doctor__role=User.Role.DOCTOR,
        doctor__hospital__isnull=True,
        doctor__is_active=True,
        doctor__email_verified_at__isnull=False,
        doctor__doctor_verified=True,
        state=LocumLink.State.ACTIVE,
        accepted_at__isnull=False,
    )


def active_link(hospital_id, doctor_id):
    """Read a current accepted link, with both scope approvals rechecked."""
    return active_links().filter(hospital_id=hospital_id, doctor_id=doctor_id).first()


@contextmanager
def locked_actor_scope(user_id, hospital_id=None):
    """Lock the actor then hospital, leaving link locks to the caller.

    Doctor callers supply the hospital scope. No other participant User is
    locked after the hospital, matching the case-service lock order.
    """
    with transaction.atomic():
        actor = User.objects.select_for_update().filter(pk=user_id).first()
        if not actor or not actor.is_active or not actor.email_verified_at:
            raise PermissionDenied
        scope_id = actor.hospital_id if actor.role in User.HOSPITAL_ROLES else hospital_id
        hospital = Hospital.objects.select_for_update().filter(pk=scope_id).first()
        if not hospital or not hospital.is_approved or not _eligible_current(actor, hospital):
            raise PermissionDenied
        yield actor, hospital


def invite_doctor(user_id, doctor_email):
    email = doctor_email.strip().lower()
    with locked_actor_scope(user_id) as (actor, hospital):
        if actor.role != User.Role.STAFF:
            raise PermissionDenied
        doctor = User.objects.filter(email=email, role=User.Role.DOCTOR).first()
        if not _eligible_current(doctor):
            raise ValidationError("An invitation could not be sent to that account.")
        link = (
            LocumLink.objects.select_for_update().filter(hospital=hospital, doctor=doctor).first()
        )
        if link and link.state in (LocumLink.State.ACTIVE, LocumLink.State.PENDING):
            raise ValidationError("An invitation or active link already exists.")
        if link is None:
            link = LocumLink.objects.create(hospital=hospital, doctor=doctor, invited_by=actor)
        else:
            # Re-invitation after decline/revoke: a fresh invitation epoch.
            link.state = LocumLink.State.PENDING
            link.invited_by = actor
            link.accepted_at = None
            link.save(update_fields=["state", "invited_by", "accepted_at"])
        # Same transaction as the invitation; the worker sends it and
        # rechecks the invitation is still pending before sending.
        queue_doctor_invitation(link, actor.pk)
        return link


def change_link(user_id, link_id, action):
    if action not in {"accept", "decline", "revoke"}:
        raise PermissionDenied
    # This read locates the lock scope only; all permissions use the locked rows.
    scope = LocumLink.objects.filter(pk=link_id).values("hospital_id").first()
    if not scope:
        raise PermissionDenied
    with locked_actor_scope(user_id, scope["hospital_id"]) as (actor, hospital):
        link = LocumLink.objects.select_for_update().filter(pk=link_id, hospital=hospital).first()
        if not link:
            raise PermissionDenied
        if action == "revoke":
            if actor.role != User.Role.STAFF or actor.hospital_id != link.hospital_id:
                raise PermissionDenied
            if link.state not in (LocumLink.State.ACTIVE, LocumLink.State.PENDING):
                raise ValidationError("This link is no longer active or pending.")
            link.state = LocumLink.State.REVOKED
        else:
            if actor.role != User.Role.DOCTOR or actor.pk != link.doctor_id:
                raise PermissionDenied
            if link.state != LocumLink.State.PENDING:
                raise ValidationError("This invitation is no longer pending.")
            link.state = LocumLink.State.ACTIVE if action == "accept" else LocumLink.State.DECLINED
            link.accepted_at = timezone.now() if action == "accept" else None
        link.save(update_fields=["state", "accepted_at"])
        return link


def set_care_worker_active(user_id, worker_id, active):
    """Hospital staff deactivate/reactivate one of their own care workers.

    Covers nurses, CHOs and CHEWs at the staff member's hospital.
    Deactivation is immediate: ``is_active=False`` fails every eligibility
    and case-authorization check, and existing sessions stop being
    accepted by Django authentication. The owner can do the same (and
    more) in the owner console. Care workers cannot deactivate each other.
    """
    with locked_actor_scope(user_id) as (actor, hospital):
        if actor.role != User.Role.STAFF:
            raise PermissionDenied
        worker = (
            User.objects.select_for_update()
            .filter(pk=worker_id, role__in=User.BEDSIDE_ROLES, hospital=hospital)
            .first()
        )
        if not worker:
            raise PermissionDenied
        if worker.is_active != active:
            worker.is_active = active
            worker.save(update_fields=["is_active"])
        return worker


def set_nurse_active(user_id, nurse_id, active):
    """Backward-compatible alias; nurses are one bedside care-worker role."""
    return set_care_worker_active(user_id, nurse_id, active)


# --- Hospital transfer (change of hospital) -------------------------------
# A nurse/CHO/CHEW or hospital team member who moves workplace asks to
# change hospital in the app. Either the destination hospital's team or
# the admin/owner approves ("Let anyone of us approve"); first decision
# wins. Doctors never transfer: they connect to many hospitals by invite.


def pending_transfer(user_id):
    return (
        HospitalTransferRequest.objects.filter(
            user_id=user_id, state=HospitalTransferRequest.State.PENDING
        )
        .select_related("from_hospital", "to_hospital")
        .first()
    )


def request_hospital_transfer(user_id, to_hospital_id):
    """Create a pending transfer request for a hospital-attached user.

    Works even when the user's current hospital is unapproved (or they
    have none yet): the destination must be an approved hospital other
    than their current one. A deactivated user cannot sign in, so they
    cannot request; approval reactivates (see decide_hospital_transfer).
    """
    with transaction.atomic():
        user = User.objects.select_for_update().filter(pk=user_id).first()
        if (
            not user
            or not user.is_active
            or not user.email_verified_at
            or user.role not in User.HOSPITAL_ROLES
        ):
            raise PermissionDenied
        destination = Hospital.objects.filter(pk=to_hospital_id, is_approved=True).first()
        if destination is None:
            raise ValidationError("Choose a hospital from the approved list.")
        if user.hospital_id == destination.pk:
            raise ValidationError("That is already your hospital. Choose a different one.")
        if pending_transfer(user.pk):
            raise ValidationError(
                "You already have a hospital change waiting for approval. "
                "Cancel it first if you want to choose a different hospital."
            )
        try:
            with transaction.atomic():
                transfer = HospitalTransferRequest.objects.create(
                    user=user,
                    from_hospital_id=user.hospital_id,
                    to_hospital=destination,
                )
                queue_transfer_requested(transfer, user.pk)
                return transfer
        except IntegrityError:
            raise ValidationError(
                "You already have a hospital change waiting for approval."
            ) from None


def cancel_hospital_transfer(user_id):
    """The requesting user withdraws their own pending request."""
    with transaction.atomic():
        request_row = (
            HospitalTransferRequest.objects.select_for_update()
            .filter(user_id=user_id, state=HospitalTransferRequest.State.PENDING)
            .first()
        )
        if request_row is None:
            raise ValidationError("There is no hospital change waiting to cancel.")
        request_row.state = HospitalTransferRequest.State.CANCELLED
        request_row.decided_at = timezone.now()
        request_row.decided_by_id = user_id
        request_row.save(update_fields=["state", "decided_at", "decided_by"])
        return request_row


def decide_hospital_transfer(actor_id, transfer_id, approve):
    """Approve or reject a pending transfer.

    Approvers: a STAFF member of the destination hospital, or the
    admin/owner (superuser). Anyone else is denied. The first decision
    wins; a second attempt finds nothing pending. On approval the user
    moves immediately, is reactivated if the old hospital had
    deactivated them (the new hospital accepting them is the decision
    that matters), and keeps their professional-registration
    verification. Old-hospital cases stay with the old hospital: case
    scoping already requires the viewer's hospital to match the case's.
    """
    with transaction.atomic():
        actor = User.objects.select_for_update().filter(pk=actor_id).first()
        if not actor or not actor.is_active or not actor.email_verified_at:
            raise PermissionDenied
        transfer = (
            HospitalTransferRequest.objects.select_for_update()
            .filter(pk=transfer_id, state=HospitalTransferRequest.State.PENDING)
            .first()
        )
        if transfer is None:
            raise ValidationError("This hospital change has already been decided.")
        is_admin = actor.is_superuser
        is_destination_staff = (
            actor.role == User.Role.STAFF and actor.hospital_id == transfer.to_hospital_id
        )
        if not (is_admin or is_destination_staff):
            raise PermissionDenied
        if not is_admin and not _eligible_current(actor):
            # Destination staff must themselves be in good standing at an
            # approved hospital to accept someone into it.
            raise PermissionDenied
        # Revalidate against current records before moving anyone.
        destination = Hospital.objects.filter(pk=transfer.to_hospital_id).first()
        if approve and (destination is None or not destination.is_approved):
            raise ValidationError(
                "That hospital is no longer approved, so the move cannot go ahead."
            )
        mover = User.objects.select_for_update().filter(pk=transfer.user_id).first()
        if mover is None or mover.role not in User.HOSPITAL_ROLES:
            raise ValidationError("This account can no longer change hospital.")
        transfer.state = (
            HospitalTransferRequest.State.APPROVED
            if approve
            else HospitalTransferRequest.State.REJECTED
        )
        transfer.decided_at = timezone.now()
        transfer.decided_by = actor
        transfer.save(update_fields=["state", "decided_at", "decided_by"])
        if approve:
            mover.hospital = destination
            mover.is_active = True
            mover.save(update_fields=["hospital", "is_active"])
        queue_transfer_decision(transfer, actor.pk)
        return transfer
