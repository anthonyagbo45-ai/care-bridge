"""Effective doctor availability: manual status over on-call windows.

All window arithmetic is done in the project timezone (Africa/Lagos), so a
window means the same wall-clock time for every hospital and doctor.
"""

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from .models import DoctorAvailability, OnCallWindow, User

# Effective statuses. ON_CALL and NOT_SET are derived, never stored as a
# manual status; they are recorded on cases as the status at send time.
AVAILABLE = DoctorAvailability.Status.AVAILABLE
BUSY = DoctorAvailability.Status.BUSY
OFF_DUTY = DoctorAvailability.Status.OFF_DUTY
ON_CALL = "ON_CALL"
NOT_SET = "NOT_SET"

EFFECTIVE_CHOICES = (
    (AVAILABLE, "Available"),
    (ON_CALL, "On call"),
    (BUSY, "Busy"),
    (OFF_DUTY, "Off duty"),
    (NOT_SET, "Availability not set"),
)

_ZONE = ZoneInfo(settings.TIME_ZONE)


@dataclass(frozen=True)
class EffectiveAvailability:
    status: str
    label: str
    until: datetime | None = None
    note: str = ""
    source: str = "not_set"  # manual | on_call | schedule | not_set

    @property
    def is_off_duty(self):
        return self.status == OFF_DUTY

    @property
    def badge_class(self):
        return f"availability-{self.status.lower().replace('_', '-')}"


def _local(now):
    if timezone.is_naive(now):
        now = timezone.make_aware(now, _ZONE)
    return now.astimezone(_ZONE)


def _at(day, at_time):
    return timezone.make_aware(datetime.combine(day, at_time), _ZONE)


def _window_until(window, local_now):
    """End datetime if ``window`` is active at ``local_now``, else None."""
    today = local_now.date()
    current = local_now.time()
    if window.crosses_midnight:
        # Starts on its weekday evening, ends the next morning.
        if window.weekday == today.weekday() and current >= window.start_time:
            return _at(today + timedelta(days=1), window.end_time)
        yesterday = today - timedelta(days=1)
        if window.weekday == yesterday.weekday() and current < window.end_time:
            return _at(today, window.end_time)
        return None
    if window.weekday == today.weekday() and window.start_time <= current < window.end_time:
        return _at(today, window.end_time)
    return None


def _next_window_start(windows, local_now):
    starts = []
    for window in windows:
        for offset in range(8):
            day = local_now.date() + timedelta(days=offset)
            if day.weekday() != window.weekday:
                continue
            start = _at(day, window.start_time)
            if start > local_now:
                starts.append(start)
                break
    return min(starts) if starts else None


def _time_label(moment, local_now):
    if moment.date() == local_now.date():
        return f"{moment:%H:%M}"
    if moment.date() == local_now.date() + timedelta(days=1):
        return f"{moment:%H:%M} tomorrow"
    return f"{moment:%a %H:%M}"


def effective_availability(doctor, now=None, *, manual=None, windows=None):
    """Resolve a doctor's effective availability at ``now``.

    ``manual``/``windows`` may be passed pre-fetched; otherwise they are
    read from the doctor's relations (using prefetched caches when present).
    """
    local_now = _local(now or timezone.now())
    if manual is None:
        manual = getattr(doctor, "availability", None)
        if manual is not None and not isinstance(manual, DoctorAvailability):
            manual = None
    if manual is not None and (manual.status_until is None or manual.status_until > local_now):
        label = DoctorAvailability.Status(manual.status).label
        if manual.status_until:
            label = f"{label} until {_time_label(_local(manual.status_until), local_now)}"
        return EffectiveAvailability(
            status=manual.status,
            label=label,
            until=manual.status_until,
            note=manual.note,
            source="manual",
        )
    if windows is None:
        windows = list(doctor.on_call_windows.all())
    else:
        windows = list(windows)
    active_until = None
    for window in windows:
        until = _window_until(window, local_now)
        if until and (active_until is None or until > active_until):
            active_until = until
    if active_until:
        return EffectiveAvailability(
            status=ON_CALL,
            label=f"On call until {_time_label(active_until, local_now)}",
            until=active_until,
            source="on_call",
        )
    if windows:
        next_start = _next_window_start(windows, local_now)
        label = "Off duty"
        if next_start:
            label = f"Off duty · on call {_time_label(next_start, local_now)}"
        return EffectiveAvailability(
            status=OFF_DUTY, label=label, until=next_start, source="schedule"
        )
    return EffectiveAvailability(status=NOT_SET, label="Availability not set")


def attach_availability(doctors, now=None):
    """Attach ``effective_availability`` to each doctor with two queries."""
    doctors = list(doctors)
    if not doctors:
        return doctors
    ids = [doctor.pk for doctor in doctors]
    manuals = {row.doctor_id: row for row in DoctorAvailability.objects.filter(doctor_id__in=ids)}
    windows = {}
    for window in OnCallWindow.objects.filter(doctor_id__in=ids):
        windows.setdefault(window.doctor_id, []).append(window)
    for doctor in doctors:
        doctor.effective_availability = effective_availability(
            doctor,
            now,
            manual=manuals.get(doctor.pk),
            windows=windows.get(doctor.pk, []),
        )
    return doctors


def availability_for_doctor_id(doctor_id, now=None):
    doctor = User.objects.filter(pk=doctor_id).first()
    if doctor is None:
        return EffectiveAvailability(status=NOT_SET, label="Availability not set")
    return attach_availability([doctor], now)[0].effective_availability


def end_of_day(now=None):
    """Next Africa/Lagos midnight after ``now``."""
    local_now = _local(now or timezone.now())
    return _at(local_now.date() + timedelta(days=1), time.min)
