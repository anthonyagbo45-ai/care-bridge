from datetime import date, datetime, time, timedelta
from functools import wraps
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.db.models import Case as DbCase
from django.db.models import F, IntegerField, Q, Value, When
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.availability import attach_availability, availability_for_doctor_id
from accounts.models import Hospital, LocumLink, User
from accounts.services import eligible
from accounts.throttles import _hit

from .forms import (
    CaseForm,
    ConsentWithdrawalForm,
    CorrectionForm,
    MessageForm,
    ReassignForm,
    ReportUploadForm,
    ResponseForm,
    UrgencyChangeForm,
)
from .models import Case, CaseEvent, Response, ResponseCorrection, VideoSession
from .services import (
    Conflict,
    add_correction,
    authorized_case,
    authorized_list,
    change_urgency,
    create_case,
    finalize_response,
    perform_action,
    reassign_case,
    send_message,
    withdraw_consent,
)
from .updates import case_revision, inbox_revision
from .urgency import URGENCY_RANK, attach_urgency_info, targets, urgency_info


def private_view(view):
    """Keep clinical HTTP responses private and avoid database-error details."""

    @wraps(view)
    @sensitive_post_parameters()
    def wrapped(request, *args, **kwargs):
        try:
            if not request.user.is_authenticated:
                response = (
                    HttpResponse("Sign in again to continue.", status=401)
                    if request.headers.get("Accept") == "application/json"
                    else redirect_to_login(request.path)
                )
            else:
                response = view(request, *args, **kwargs)
        except PermissionDenied:
            response = HttpResponse(
                "This record or action is not available to your account.", status=403
            )
        except Conflict as error:
            response = HttpResponse(str(error), status=409)
        except ValidationError:
            response = HttpResponse("Check the submitted information and try again.", status=400)
        except DatabaseError:
            # The service transaction has rolled back before this handler runs.
            response = HttpResponse(
                "The service is temporarily unavailable. Please try again.", status=503
            )
        response["Cache-Control"] = "private, no-store, max-age=0"
        response["Pragma"] = "no-cache"
        response["Referrer-Policy"] = "same-origin"
        patch_vary_headers(response, ["Cookie"])
        return response

    return wrapped


def _form_errors(form, error):
    if hasattr(error, "message_dict"):
        for field, errors in error.message_dict.items():
            form.add_error(field if field in form.fields else None, errors)
    else:
        form.add_error(None, error)


SEARCH_SESSION_KEY = "case_search_query"
SEARCH_MAX_LENGTH = 100
FILTER_PARAMS = ("view", "status", "mode", "urgency", "doctor", "hospital", "from", "to", "sort")
SORT_ORDERS = {
    "newest": ("-created_at", "-pk"),
    "oldest": ("created_at", "pk"),
    "updated": ("-updated_at", "-created_at", "-pk"),
}
ATTENTION_STATUSES = {
    User.Role.DOCTOR: (Case.Status.PENDING, Case.Status.IN_REVIEW),
    # Corrections return a case to RESPONDED, so they are included here.
    User.Role.STAFF: (Case.Status.RESPONDED,),
    User.Role.NURSE: (Case.Status.RESPONDED,),
    User.Role.CHO: (Case.Status.RESPONDED,),
    User.Role.CHEW: (Case.Status.RESPONDED,),
}


def _filter_params(source):
    """Allowlisted, length-capped filter values safe for a redirect URL.

    The patient search term is deliberately never included: it is a patient
    identifier and must stay out of URLs, browser history and request logs.
    """
    params = {}
    for key in FILTER_PARAMS:
        value = str(source.get(key, "")).strip()[:40]
        if value:
            params[key] = value
    return params


def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _apply_filters(request, user, cases):
    """Narrow an already-authorized queryset by search and filters.

    Returns (queryset, context) where context carries the validated filter
    state for the template. Invalid values are ignored with a friendly
    message; they never widen the authorized scope.
    """
    params = _filter_params(request.GET)
    errors = []
    active = []
    # Person choices come from the unfiltered authorized scope, so a user can
    # only ever pick (or probe) people already connected to their cases, and
    # combining filters never makes a valid choice disappear.
    if user.role in User.HOSPITAL_ROLES:
        person_choices = list(
            User.objects.filter(pk__in=cases.values("doctor_id"))
            .order_by("first_name", "last_name", "email")
            .distinct()
        )
        person_key, person_field, person_label = "doctor", "doctor_id", "Doctor"
    else:
        person_choices = list(
            Hospital.objects.filter(pk__in=cases.values("hospital_id")).order_by("name").distinct()
        )
        person_key, person_field, person_label = "hospital", "hospital_id", "Hospital"
    search_query = str(request.session.get(SEARCH_SESSION_KEY, "")).strip()[:SEARCH_MAX_LENGTH]
    if search_query:
        cases = cases.filter(
            Q(patient_name__icontains=search_query) | Q(patient_reference__icontains=search_query)
        )
        active.append("Search active")

    view = params.get("view", "")
    if view == "attention":
        cases = cases.filter(status__in=ATTENTION_STATUSES[user.role])
        active.append("Needs my attention")
    elif view:
        errors.append("That view is not available, so it was ignored.")
        params.pop("view")

    status = params.get("status", "")
    if status:
        if status in Case.Status.values:
            cases = cases.filter(status=status)
            active.append(f"Status: {Case.Status(status).label}")
        else:
            errors.append("That status filter is not valid, so it was ignored.")
            params.pop("status")

    mode = params.get("mode", "")
    if mode:
        if mode in Case.ReviewMode.values:
            cases = cases.filter(review_mode=mode)
            active.append(f"Review: {Case.ReviewMode(mode).label}")
        else:
            errors.append("That review-type filter is not valid, so it was ignored.")
            params.pop("mode")

    urgency = params.get("urgency", "")
    if urgency:
        if urgency in Case.Urgency.values:
            cases = cases.filter(urgency=urgency)
            active.append(f"Urgency: {Case.Urgency(urgency).label}")
        else:
            errors.append("That urgency filter is not valid, so it was ignored.")
            params.pop("urgency")

    # The other role's parameter is meaningless here; drop it quietly.
    params.pop("hospital" if person_key == "doctor" else "doctor", None)
    person_value = params.get(person_key, "")
    if person_value:
        # Doctor ids are integers and hospital ids are UUIDs; compare the
        # string form against the scoped choices either way.
        match = next((choice for choice in person_choices if str(choice.pk) == person_value), None)
        if match is None:
            errors.append(
                f"That {person_label.lower()} filter is not available, so it was ignored."
            )
            params.pop(person_key)
        else:
            cases = cases.filter(**{person_field: match.pk})
            name = match.get_full_name() or match.email if isinstance(match, User) else match.name
            active.append(f"{person_label}: {name}")

    zone = ZoneInfo(settings.TIME_ZONE)
    date_from = _parse_date(params.get("from")) if params.get("from") else None
    date_to = _parse_date(params.get("to")) if params.get("to") else None
    if params.get("from") and date_from is None:
        errors.append("The start date was not valid, so it was ignored.")
        params.pop("from")
    if params.get("to") and date_to is None:
        errors.append("The end date was not valid, so it was ignored.")
        params.pop("to")
    if date_from and date_to and date_from > date_to:
        errors.append("The start date is after the end date, so the date filter was ignored.")
        params.pop("from")
        params.pop("to")
        date_from = date_to = None
    if date_from:
        start = timezone.make_aware(datetime.combine(date_from, time.min), zone)
        cases = cases.filter(created_at__gte=start)
        active.append(f"From {date_from:%d %b %Y}")
    if date_to:
        end = timezone.make_aware(datetime.combine(date_to + timedelta(days=1), time.min), zone)
        cases = cases.filter(created_at__lt=end)
        active.append(f"To {date_to:%d %b %Y}")

    sort = params.get("sort", "newest")
    if sort not in SORT_ORDERS:
        errors.append("That sorting option is not valid, so newest first is shown.")
        sort = "newest"
        params.pop("sort", None)
    if view == "attention" and "sort" not in params:
        # Critical and overdue first, then earliest deadline. Deadlines are
        # annotated per urgency/status so ordering happens in the database.
        deadline_cases = []
        for level in Case.Urgency.values:
            accept_target, respond_target = targets(level)
            deadline_cases.append(
                When(
                    urgency=level,
                    status=Case.Status.PENDING,
                    then=F("assigned_at") + Value(accept_target),
                )
            )
            deadline_cases.append(
                When(
                    urgency=level,
                    status=Case.Status.IN_REVIEW,
                    then=F("accepted_at") + Value(respond_target),
                )
            )
        cases = cases.annotate(
            _urgency_rank=DbCase(
                *[When(urgency=level, then=Value(rank)) for level, rank in URGENCY_RANK.items()],
                default=Value(0),
                output_field=IntegerField(),
            ),
            _deadline=DbCase(*deadline_cases, default=None),
        ).order_by("-_urgency_rank", F("_deadline").asc(nulls_last=True), "-created_at", "-pk")
    else:
        cases = cases.order_by(*SORT_ORDERS[sort])

    context = {
        "search_query": search_query,
        "filter_params": params,
        "filter_querystring": urlencode(params),
        "filter_errors": errors,
        "active_filters": active,
        "person_choices": person_choices,
        "person_key": person_key,
        "person_label": person_label,
        "status_choices": Case.Status.choices,
        "mode_choices": Case.ReviewMode.choices,
        "urgency_choices": Case.Urgency.choices,
        "sort": sort,
        "has_active_filters": bool(active),
    }
    return cases, context


@private_view
@require_GET
def case_list(request):
    # Pending doctors and hospitals see their own approval/link status, with no
    # patient queryset created or evaluated for their account.
    if not eligible(request.user):
        return redirect("accounts:links")
    with authorized_list(request.user.pk) as (user, cases):
        # Take the marker first, from the complete authorized inbox: a change
        # outside the current filter may prompt a harmless refresh, but no
        # filtered-out content enters the marker. A concurrent change may
        # cause a refresh prompt, but must never be absorbed by a marker
        # newer than UI.
        revision = inbox_revision(user.pk, cases)
        total_count = cases.count()
        filtered, filter_context = _apply_filters(request, user, cases)
        page = Paginator(filtered, 20).get_page(request.GET.get("page"))
        page.object_list = attach_urgency_info(list(page.object_list))
        if user.role in User.HOSPITAL_ROLES:
            # Only doctors with an active link to this hospital reveal
            # their current availability; revoked-link history shows none.
            active_doctor_ids = set(
                LocumLink.objects.filter(
                    hospital_id=user.hospital_id, state=LocumLink.State.ACTIVE
                ).values_list("doctor_id", flat=True)
            )
            doctors = {
                case.doctor_id: case.doctor
                for case in page.object_list
                if case.doctor_id in active_doctor_ids
            }
            attach_availability(doctors.values())
            for case in page.object_list:
                doctor = doctors.get(case.doctor_id)
                case.doctor_availability = doctor.effective_availability if doctor else None
        return render(
            request,
            "care/case_list.html",
            {
                "cases": page,
                "page_obj": page,
                "total_count": total_count,
                "is_staff_user": user.role == User.Role.STAFF,
                "is_nurse": user.role in User.BEDSIDE_ROLES,
                "is_doctor": user.role == User.Role.DOCTOR,
                "updates_revision": revision,
                **filter_context,
            },
        )


@private_view
@require_POST
def case_search(request):
    """Store the patient search term in the session, never in a URL.

    The form also carries the non-sensitive filters; they are redirected as
    GET parameters so pagination and sharing a filtered view stay simple,
    while the search term itself only ever travels in this POST body
    (masked by sensitive_post_parameters and absent from request logs).
    """
    if not eligible(request.user):
        return redirect("accounts:links")
    action = request.POST.get("action", "apply")
    if action == "clear_all":
        request.session.pop(SEARCH_SESSION_KEY, None)
        return redirect("care:case-list")
    if action == "clear_search":
        request.session.pop(SEARCH_SESSION_KEY, None)
    else:
        query = str(request.POST.get("q", "")).strip()[:SEARCH_MAX_LENGTH]
        if query:
            request.session[SEARCH_SESSION_KEY] = query
        else:
            request.session.pop(SEARCH_SESSION_KEY, None)
    params = _filter_params(request.POST)
    url = reverse("care:case-list")
    if params:
        url = f"{url}?{urlencode(params)}"
    return redirect(url)


@private_view
@require_GET
def inbox_updates(request):
    with authorized_list(request.user.pk) as (user, cases):
        return JsonResponse({"revision": inbox_revision(user.pk, cases)})


@private_view
@require_GET
def case_updates(request, case_id):
    with authorized_case(request.user.pk, case_id) as (user, case, _link):
        return JsonResponse({"revision": case_revision(user.pk, case)})


@private_view
@require_http_methods(["GET", "POST"])
def case_create(request):
    with authorized_list(request.user.pk) as (user, _cases):
        if user.role not in User.HOSPITAL_ROLES:
            raise PermissionDenied
        specialty = request.GET.get("specialty", "")
        if specialty not in User.Specialty.values:
            specialty = ""
        form = CaseForm(
            request.POST if request.method == "POST" else None,
            user=user,
            specialty=specialty or None,
        )
        if request.method == "POST" and form.is_valid():
            try:
                case = create_case(user.pk, form.cleaned_data)
            except ValidationError as error:
                _form_errors(form, error)
            else:
                messages.success(request, "Case sent to the doctor.")
                return redirect("care:case-detail", case_id=case.pk)
        return render(
            request,
            "care/case_form.html",
            {
                "form": form,
                "specialty_choices": User.Specialty.choices,
                "selected_specialty": specialty,
            },
        )


def _render_detail(
    request,
    case_id,
    *,
    response_form=None,
    correction_form=None,
    withdrawal_form=None,
    urgency_form=None,
    reassign_form=None,
    message_form=None,
    status=200,
):
    from .media import configured

    with authorized_case(request.user.pk, case_id) as (user, case, link):
        revision = case_revision(user.pk, case)
        # Current availability is only for the doctor themselves or a
        # hospital with an active link; a revoked link reveals nothing new.
        show_doctor_availability = user.role == User.Role.DOCTOR or (
            link is not None and link.state == LocumLink.State.ACTIVE
        )
        doctor_availability = (
            availability_for_doctor_id(case.doctor_id) if show_doctor_availability else None
        )
        doctor = user.role == User.Role.DOCTOR
        staff = user.role == User.Role.STAFF
        nurse = user.role in User.BEDSIDE_ROLES
        hospital_side = user.role in User.HOSPITAL_ROLES
        in_review = case.status == Case.Status.IN_REVIEW
        response = Response.objects.filter(case=case).select_related("doctor").first()
        active_video = VideoSession.objects.filter(case=case, ended_at__isnull=True).first()
        can_change_urgency = (
            staff
            and not case.consent_withdrawn
            and case.status in (Case.Status.PENDING, Case.Status.IN_REVIEW)
        )
        can_reassign = (
            staff
            and not case.consent_withdrawn
            and case.status in (Case.Status.PENDING, Case.Status.DECLINED)
        )
        if urgency_form is None and can_change_urgency:
            urgency_form = UrgencyChangeForm(initial={"urgency": case.urgency})
        if reassign_form is None and can_reassign:
            reassign_form = ReassignForm(user=user, current_doctor_id=case.doctor_id)
        timeline = list(
            case.events.exclude(event=CaseEvent.Event.READ)
            .select_related("actor")
            .order_by("created_at", "id")
        )
        context = {
            "case": case,
            "urgency_info": urgency_info(case),
            "can_change_urgency": can_change_urgency,
            "urgency_form": urgency_form,
            "can_reassign": can_reassign,
            "reassign_form": reassign_form,
            "timeline": timeline,
            "response": response,
            "reports": list(case.reports.all()),
            "is_staff_user": staff,
            "is_nurse": nurse,
            "is_doctor": doctor,
            "messages_thread": list(case.messages.select_related("author").all()),
            "can_message": not case.consent_withdrawn
            and case.status not in (Case.Status.CANCELLED, Case.Status.DECLINED),
            "message_form": message_form or MessageForm(),
            "can_accept": doctor and case.status == Case.Status.PENDING,
            "can_respond": doctor and in_review,
            "can_ack": hospital_side and case.status == Case.Status.RESPONDED,
            "can_cancel": staff and case.status in (Case.Status.PENDING, Case.Status.IN_REVIEW),
            "can_upload": hospital_side
            and not case.consent_withdrawn
            and case.status in (Case.Status.PENDING, Case.Status.IN_REVIEW),
            "corrections": list(
                ResponseCorrection.objects.filter(response__case=case).select_related("doctor")
            )
            if response
            else [],
            "can_correct": doctor
            and bool(response)
            and not case.consent_withdrawn
            and case.status in (Case.Status.RESPONDED, Case.Status.ACKNOWLEDGED),
            "correction_form": correction_form or CorrectionForm(),
            "can_withdraw_consent": hospital_side and not case.consent_withdrawn,
            "withdrawal_form": withdrawal_form or ConsentWithdrawalForm(),
            "can_request_video": doctor and in_review and case.review_mode == Case.ReviewMode.TEXT,
            "can_record_video_consent": hospital_side
            and not case.consent_withdrawn
            and in_review
            and case.review_mode == Case.ReviewMode.VIDEO
            and not case.video_consent_at,
            "response_form": (response_form if response_form is not None else ResponseForm())
            if doctor and in_review
            else None,
            "upload_form": ReportUploadForm(),
            "video_available": configured(),
            "doctor_availability": doctor_availability,
            "active_video": active_video,
            "updates_revision": revision,
        }
        CaseEvent.objects.create(case=case, actor=user, event=CaseEvent.Event.READ)
        return render(request, "care/case_detail.html", context, status=status)


@private_view
@require_GET
def case_detail(request, case_id):
    return _render_detail(request, case_id)


@private_view
@require_POST
def case_action(request, case_id, action):
    perform_action(
        request.user.pk, case_id, action, video_consent=request.POST.get("video_consent") == "on"
    )
    messages.success(request, "Case updated.")
    return redirect("care:case-detail", case_id=case_id)


@private_view
@require_POST
def case_respond(request, case_id):
    if not _hit("consultation-confirm", str(request.user.pk), 6, 60):
        response = HttpResponse("Too many confirmation attempts. Try again shortly.", status=429)
        response["Retry-After"] = "60"
        return response
    with authorized_case(request.user.pk, case_id) as (user, case, _link):
        if user.role != User.Role.DOCTOR:
            raise PermissionDenied
        if case.status != Case.Status.IN_REVIEW:
            raise Conflict("A final response cannot be added in the current case state.")
        form = ResponseForm(request.POST)
        if form.is_valid():
            try:
                finalize_response(user.pk, case_id, form.cleaned_data)
            except ValidationError as error:
                _form_errors(form, error)
            else:
                messages.success(request, "Your final written consultation has been recorded.")
                return redirect("care:case-detail", case_id=case_id)
        return _render_detail(request, case_id, response_form=form, status=400)


@private_view
@require_POST
def case_correct(request, case_id):
    if not _hit("consultation-confirm", str(request.user.pk), 6, 60):
        response = HttpResponse("Too many confirmation attempts. Try again shortly.", status=429)
        response["Retry-After"] = "60"
        return response
    with authorized_case(request.user.pk, case_id) as (user, case, _link):
        if user.role != User.Role.DOCTOR:
            raise PermissionDenied
        form = CorrectionForm(request.POST)
        if form.is_valid():
            try:
                add_correction(user.pk, case_id, form.cleaned_data)
            except ValidationError as error:
                _form_errors(form, error)
            else:
                messages.success(
                    request,
                    "Correction recorded. The hospital must acknowledge the corrected record.",
                )
                return redirect("care:case-detail", case_id=case_id)
        return _render_detail(request, case_id, correction_form=form, status=400)


@private_view
@require_POST
def case_withdraw_consent(request, case_id):
    with authorized_case(request.user.pk, case_id) as (user, case, _link):
        if user.role not in User.HOSPITAL_ROLES:
            raise PermissionDenied
        form = ConsentWithdrawalForm(request.POST)
        if form.is_valid():
            try:
                withdraw_consent(user.pk, case_id, form.cleaned_data)
            except ValidationError as error:
                _form_errors(form, error)
            else:
                messages.success(
                    request,
                    "Consent withdrawal recorded. The doctor no longer has access to this case.",
                )
                return redirect("care:case-detail", case_id=case_id)
        return _render_detail(request, case_id, withdrawal_form=form, status=400)


@private_view
@require_POST
def case_urgency(request, case_id):
    with authorized_case(request.user.pk, case_id) as (user, case, _link):
        if user.role != User.Role.STAFF:
            raise PermissionDenied
        form = UrgencyChangeForm(request.POST)
        if form.is_valid():
            try:
                change_urgency(user.pk, case_id, form.cleaned_data["urgency"])
            except ValidationError as error:
                _form_errors(form, error)
            else:
                messages.success(request, "Case urgency updated. The doctor has been notified.")
                return redirect("care:case-detail", case_id=case_id)
        return _render_detail(request, case_id, urgency_form=form, status=400)


@private_view
@require_POST
def case_reassign(request, case_id):
    with authorized_case(request.user.pk, case_id) as (user, case, _link):
        if user.role != User.Role.STAFF:
            raise PermissionDenied
        form = ReassignForm(request.POST, user=user, current_doctor_id=case.doctor_id)
        if form.is_valid():
            try:
                reassign_case(user.pk, case_id, form.cleaned_data)
            except ValidationError as error:
                _form_errors(form, error)
            else:
                messages.success(request, "Case reassigned. The new doctor has been notified.")
                return redirect("care:case-detail", case_id=case_id)
        return _render_detail(request, case_id, reassign_form=form, status=400)


@private_view
@require_POST
def case_message(request, case_id):
    if not _hit("case-message", str(request.user.pk), 20, 60):
        response = HttpResponse("Too many messages. Try again shortly.", status=429)
        response["Retry-After"] = "60"
        return response
    form = MessageForm(request.POST)
    if form.is_valid():
        try:
            send_message(request.user.pk, case_id, form.cleaned_data["body"])
        except ValidationError as error:
            _form_errors(form, error)
        else:
            messages.success(request, "Message sent.")
            return redirect("care:case-detail", case_id=case_id)
    return _render_detail(request, case_id, message_form=form, status=400)


def _verification_status(user):
    if user.role == User.Role.DOCTOR:
        if user.verification_current():
            text = "Licence verified"
            if user.doctor_verification_expires_at:
                text += f" · expires {user.doctor_verification_expires_at:%d %b %Y}"
            return text
        if user.verification_expired:
            return "Licence verification expired — re-verification required"
        return "Awaiting owner licence verification"
    if user.role in User.BEDSIDE_ROLES:
        if user.registration_current():
            text = f"{user.registration_body} registration verified"
            if user.registration_expires_at:
                text += f" · expires {user.registration_expires_at:%d %b %Y}"
            return text
        if user.registration_expired:
            return f"{user.registration_body} verification expired — re-verification required"
        return f"Awaiting owner {user.registration_body} verification"
    if user.hospital_id:
        return "Hospital approved" if user.hospital.is_approved else "Hospital awaiting approval"
    return ""


@private_view
@require_GET
def dashboard(request):
    """Role dashboard landing page; every count uses authorized scope."""
    from django.db.models import Count

    from .models import CaseMessage

    user = User.objects.select_related("hospital").filter(pk=request.user.pk).first()
    if not user or not user.is_active or not user.email_verified_at:
        raise PermissionDenied
    context = {
        "user": user,
        "role_title": f"{user.get_role_display()} dashboard",
        "verification_status": _verification_status(user),
        "eligible": eligible(user),
        "status_counts": [],
        "urgency_counts": [],
        "recent_cases": [],
        "recent_messages": [],
        "attention_count": 0,
        "overdue_count": 0,
        "awaiting_ack_count": 0,
        "awaiting_response_count": 0,
        "availability": None,
        "chews": [],
        "chew_case_counts": [],
        "team_counts": [],
        "doctor_specialty_counts": [],
    }
    if not context["eligible"]:
        return render(request, "care/dashboard.html", context)
    with authorized_list(user.pk) as (actor, cases):
        context["user"] = actor
        by_status = {
            row["status"]: row["n"] for row in cases.values("status").annotate(n=Count("id"))
        }
        context["status_counts"] = [
            (label, by_status.get(value, 0)) for value, label in Case.Status.choices
        ]
        by_urgency = {
            row["urgency"]: row["n"]
            for row in cases.filter(status__in=(Case.Status.PENDING, Case.Status.IN_REVIEW))
            .values("urgency")
            .annotate(n=Count("id"))
        }
        context["urgency_counts"] = [
            (label, by_urgency.get(value, 0)) for value, label in Case.Urgency.choices
        ]
        context["attention_count"] = cases.filter(status__in=ATTENTION_STATUSES[actor.role]).count()
        context["awaiting_ack_count"] = by_status.get(Case.Status.RESPONDED, 0)
        context["awaiting_response_count"] = by_status.get(Case.Status.PENDING, 0) + by_status.get(
            Case.Status.IN_REVIEW, 0
        )
        waiting = list(cases.filter(status__in=(Case.Status.PENDING, Case.Status.IN_REVIEW))[:200])
        context["overdue_count"] = sum(
            1 for case in attach_urgency_info(waiting) if case.urgency_info.overdue
        )
        context["recent_cases"] = attach_urgency_info(list(cases[:5]))
        context["recent_messages"] = list(
            CaseMessage.objects.filter(case__in=cases)
            .exclude(author=actor)
            .select_related("case", "author")
            .order_by("-created_at")[:5]
        )
        if actor.role == User.Role.DOCTOR:
            context["availability"] = availability_for_doctor_id(actor.pk)
        if actor.role == User.Role.CHO:
            # Supervision is aggregate-only by design: a CHO sees the CHEW
            # roster at their facility and case counts by status, never
            # patient details or case access for CHEWs' cases.
            context["chews"] = list(
                User.objects.filter(role=User.Role.CHEW, hospital_id=actor.hospital_id).order_by(
                    "first_name", "email"
                )
            )
            chew_counts = {
                row["status"]: row["n"]
                for row in Case.objects.filter(
                    hospital_id=actor.hospital_id, created_by__role=User.Role.CHEW
                )
                .values("status")
                .annotate(n=Count("id"))
            }
            context["chew_case_counts"] = [
                (label, chew_counts.get(value, 0)) for value, label in Case.Status.choices
            ]
        if actor.role == User.Role.STAFF:
            team = {
                row["role"]: row["n"]
                for row in User.objects.filter(
                    hospital_id=actor.hospital_id, role__in=User.BEDSIDE_ROLES
                )
                .values("role")
                .annotate(n=Count("id"))
            }
            context["team_counts"] = [
                (User.Role(role).label, team.get(role, 0)) for role in User.BEDSIDE_ROLES
            ]
            context["doctor_specialty_counts"] = [
                (
                    User.Specialty(row["doctor__specialty"]).label
                    if row["doctor__specialty"]
                    else "Specialty not set",
                    row["n"],
                )
                for row in LocumLink.objects.filter(
                    hospital_id=actor.hospital_id,
                    state=LocumLink.State.ACTIVE,
                    accepted_at__isnull=False,
                )
                .values("doctor__specialty")
                .annotate(n=Count("id"))
                .order_by("doctor__specialty")
            ]
        return render(request, "care/dashboard.html", context)
