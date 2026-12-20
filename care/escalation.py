"""Response-time escalation, driven by the process_tasks worker.

For each waiting case the worker checks the accept-by target (PENDING,
measured from assignment) and the respond-by target (IN_REVIEW, measured
from acceptance):

- stage 1 at the target: reminder email to the doctor;
- stage 2 at twice the target: escalation email to the doctor and the
  hospital case creator, and the case is flagged escalated in the UI.

Each stage fires at most once per assignment/acceptance epoch: stage
markers on the case are set in the same transaction that queues the
notification, and rows are locked per case, so repeated or concurrent
worker runs cannot double-fire. If the worker first sees a case already
past stage 2, only the escalation fires (the reminder is superseded, not
sent late as well). Reassignment and urgency raises reset the relevant
markers. Emails are privacy-safe (urgency level only, no patient details)
and the outbox re-checks authorization again at send time, so a case
accepted/responded/cancelled/withdrawn in the meantime sends nothing.
"""

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Case, CaseEvent, NotificationOutbox
from .notifications import queue_notification
from .urgency import targets

Kind = NotificationOutbox.Kind

_PHASES = {
    Case.Status.PENDING: (
        "assigned_at",
        "accept_reminder_at",
        "accept_escalated_at",
        Kind.ACCEPT_REMINDER,
        Kind.ACCEPT_ESCALATED,
        CaseEvent.Event.ACCEPT_REMINDER,
        CaseEvent.Event.ACCEPT_ESCALATED,
        0,
    ),
    Case.Status.IN_REVIEW: (
        "accepted_at",
        "respond_reminder_at",
        "respond_escalated_at",
        Kind.RESPOND_REMINDER,
        Kind.RESPOND_ESCALATED,
        CaseEvent.Event.RESPOND_REMINDER,
        CaseEvent.Event.RESPOND_ESCALATED,
        1,
    ),
}


def _fire(case, now, counts):
    phase = _PHASES.get(case.status)
    if phase is None or case.consent_withdrawn:
        return
    (
        base_field,
        reminder_field,
        escalated_field,
        reminder_kind,
        escalated_kind,
        reminder_event,
        escalated_event,
        target_index,
    ) = phase
    base = getattr(case, base_field) or case.created_at
    if base is None:
        return
    target = targets(case.urgency)[target_index]
    epoch = f"{base.isoformat()}:{case.urgency}:{case.doctor_id}"
    changed = []
    if now >= base + 2 * target and getattr(case, escalated_field) is None:
        # Stage 2. A never-fired stage 1 is superseded, not sent as well.
        if getattr(case, reminder_field) is None:
            setattr(case, reminder_field, now)
            changed.append(reminder_field)
        setattr(case, escalated_field, now)
        changed.append(escalated_field)
        queue_notification(
            escalated_kind, case, case.doctor_id, None, dedupe_suffix=f"{epoch}:doctor"
        )
        queue_notification(
            escalated_kind, case, case.created_by_id, None, dedupe_suffix=f"{epoch}:hospital"
        )
        CaseEvent.objects.create(case=case, actor=None, event=escalated_event)
        counts["escalated"] += 1
    elif now >= base + target and getattr(case, reminder_field) is None:
        setattr(case, reminder_field, now)
        changed.append(reminder_field)
        queue_notification(reminder_kind, case, case.doctor_id, None, dedupe_suffix=epoch)
        CaseEvent.objects.create(case=case, actor=None, event=reminder_event)
        counts["reminders"] += 1
    if changed:
        case.save(update_fields=[*changed, "updated_at"])


def run_escalations(now=None, limit=100):
    """Fire due reminder/escalation stages; return counts only."""
    now = now or timezone.now()
    counts = {"checked": 0, "reminders": 0, "escalated": 0}
    candidate_ids = list(
        Case.objects.filter(
            Q(status=Case.Status.PENDING) | Q(status=Case.Status.IN_REVIEW),
            consent_withdrawn_at__isnull=True,
        )
        .order_by("created_at", "pk")
        .values_list("pk", flat=True)[: max(0, min(int(limit), 500))]
    )
    for case_id in candidate_ids:
        with transaction.atomic():
            case = Case.objects.select_for_update().filter(pk=case_id).first()
            if not case or case.status not in _PHASES or case.consent_withdrawn:
                continue
            counts["checked"] += 1
            _fire(case, now, counts)
    return counts
