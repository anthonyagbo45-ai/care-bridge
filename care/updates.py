"""Small, private change markers for open consultation pages.

Only keyed digests leave the server. Read-audit events and scan retry timestamps
are deliberately excluded so polling does not manufacture its own updates.
"""

import json

from django.db.models import Count, Max
from django.utils.crypto import salted_hmac

from .models import CaseMessage, Report, ResponseCorrection, VideoSession


def _revision(user_id, scope, state):
    payload = json.dumps([str(user_id), scope, state], default=str, sort_keys=True)
    return salted_hmac("care-bridge.page-updates.v1", payload, algorithm="sha256").hexdigest()


def inbox_revision(user_id, cases):
    # Aggregate the complete authorized inbox, including cases on other pages.
    # No patient field or user-controlled content enters this change marker.
    state = cases.aggregate(count=Count("pk"), latest=Max("updated_at"))
    return _revision(user_id, "inbox", state)


def case_revision(user_id, case):
    reports = list(Report.objects.filter(case=case).order_by("pk").values_list("pk", "state"))
    calls = list(
        VideoSession.objects.filter(case=case)
        .order_by("pk")
        .values_list("pk", "cleanup_state", "ended_at", "version")
    )
    corrections = list(
        ResponseCorrection.objects.filter(response__case=case)
        .order_by("pk")
        .values_list("pk", "acknowledged_at")
    )
    messages_state = CaseMessage.objects.filter(case=case).aggregate(
        count=Count("pk"), latest=Max("created_at")
    )
    state = [
        case.updated_at,
        messages_state,
        case.status,
        case.review_mode,
        case.video_consent_at,
        case.consent_withdrawn_at,
        case.urgency,
        case.doctor_id,
        case.assigned_at,
        case.accept_reminder_at,
        case.accept_escalated_at,
        case.respond_reminder_at,
        case.respond_escalated_at,
        reports,
        calls,
        corrections,
    ]
    return _revision(user_id, str(case.pk), state)
