"""Urgency levels, response-time targets and waiting-time presentation.

Targets are service goals that drive reminders and escalation; they are
not a promise that a doctor will respond in time. Critical cases still
follow onsite emergency procedures first.
"""

from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .models import Case

URGENCY_RANK = {
    Case.Urgency.ROUTINE: 0,
    Case.Urgency.URGENT: 1,
    Case.Urgency.CRITICAL: 2,
}

DEFAULT_TARGETS_MINUTES = {
    Case.Urgency.CRITICAL: (10, 30),
    Case.Urgency.URGENT: (30, 120),
    Case.Urgency.ROUTINE: (240, 1440),
}


def targets(urgency):
    """Return (accept_by, respond_by) timedeltas for an urgency level."""
    configured = getattr(settings, "URGENCY_TARGETS_MINUTES", {}) or {}
    accept_minutes, respond_minutes = configured.get(
        urgency, DEFAULT_TARGETS_MINUTES.get(urgency, DEFAULT_TARGETS_MINUTES[Case.Urgency.ROUTINE])
    )
    return timedelta(minutes=accept_minutes), timedelta(minutes=respond_minutes)


def accept_deadline(case):
    base = case.assigned_at or case.created_at
    if base is None:
        return None
    return base + targets(case.urgency)[0]


def respond_deadline(case):
    if case.accepted_at is None:
        return None
    return case.accepted_at + targets(case.urgency)[1]


def format_duration(delta):
    """Human duration like '35m', '2h 14m' or '1d 3h' (never negative)."""
    total_minutes = max(0, int(delta.total_seconds() // 60))
    days, remainder = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(remainder, 60)
    if days:
        return f"{days}d {hours}h" if hours else f"{days}d"
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    return f"{minutes}m"


def format_target(delta):
    return format_duration(delta)


@dataclass(frozen=True)
class UrgencyInfo:
    urgency: str
    label: str
    badge_class: str
    phase: str  # "accept", "respond" or "" when no clock is running
    waiting_label: str
    deadline: object
    overdue: bool
    overdue_label: str
    escalated: bool
    reminded: bool
    accept_target_label: str
    respond_target_label: str


def urgency_info(case, now=None):
    """Server-rendered waiting/escalation state for inbox and detail."""
    now = now or timezone.now()
    accept_target, respond_target = targets(case.urgency)
    phase = ""
    base = None
    deadline = None
    reminded = False
    escalated = False
    if case.status == Case.Status.PENDING and not case.consent_withdrawn:
        phase = "accept"
        base = case.assigned_at or case.created_at
        deadline = accept_deadline(case)
        reminded = case.accept_reminder_at is not None
        escalated = case.accept_escalated_at is not None
    elif case.status == Case.Status.IN_REVIEW and not case.consent_withdrawn:
        phase = "respond"
        base = case.accepted_at
        deadline = respond_deadline(case)
        reminded = case.respond_reminder_at is not None
        escalated = case.respond_escalated_at is not None
    waiting_label = ""
    overdue = False
    overdue_label = ""
    if phase and base is not None:
        waiting_label = f"Waiting {format_duration(now - base)}"
        if deadline is not None and now > deadline:
            overdue = True
            overdue_label = f"Overdue by {format_duration(now - deadline)}"
    return UrgencyInfo(
        urgency=case.urgency,
        label=case.get_urgency_display(),
        badge_class=f"urgency-{case.urgency.lower()}",
        phase=phase,
        waiting_label=waiting_label,
        deadline=deadline,
        overdue=overdue,
        overdue_label=overdue_label,
        escalated=escalated,
        reminded=reminded,
        accept_target_label=format_target(accept_target),
        respond_target_label=format_target(respond_target),
    )


def attach_urgency_info(cases, now=None):
    now = now or timezone.now()
    for case in cases:
        case.urgency_info = urgency_info(case, now)
    return cases
