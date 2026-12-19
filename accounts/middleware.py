"""Pending-MFA and mandatory-enrollment isolation.

Implemented as a ``process_view`` hook so it runs for every resolved view —
cases, reports, video, links, owner admin, and any future view — with no
per-view check to forget. An authenticated user who still owes a second
factor can reach only the MFA challenge, sign-out and static assets. The
same applies to users who must enroll because ``MFA_REQUIRED=1``: only the
account security/enrollment pages, sign-out and static assets. Because the
check keys off the session's verified marker rather than the login view,
the owner-admin login path is covered too.
"""

import time
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth import logout
from django.http import HttpResponseRedirect
from django.urls import reverse

from .mfa import PENDING_TTL_SECONDS, session_mfa_verified

_CHALLENGE_ALLOWED = {"accounts:mfa-challenge", "logout"}
_ENROLL_ALLOWED = {
    "accounts:security",
    "accounts:mfa-enroll",
    "accounts:mfa-enroll-confirm",
    "logout",
}


def _redirect(url):
    response = HttpResponseRedirect(url)
    response["Cache-Control"] = "private, no-store, max-age=0"
    response["Pragma"] = "no-cache"
    return response


class MfaMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        if request.path.startswith(settings.STATIC_URL) or request.path == "/favicon.ico":
            return None

        # Sessions created before a disable/owner-reset carry the old
        # version and stop being accepted. A session with no version yet
        # (e.g. just signed in through the owner console) adopts the
        # current one; stored sessions are also deleted on disable/reset.
        version = request.session.get("mfa_version")
        if version is not None and version != user.mfa_session_version:
            logout(request)
            return _redirect(reverse("login"))
        if version is None:
            request.session["mfa_version"] = user.mfa_session_version

        view_name = ""
        if getattr(request, "resolver_match", None) is not None:
            view_name = request.resolver_match.view_name or ""

        if user.mfa_enabled and not session_mfa_verified(request, user):
            since = request.session.get("mfa_pending_since")
            now = int(time.time())
            if since is None:
                request.session["mfa_pending_since"] = now
            elif now - int(since) > PENDING_TTL_SECONDS:
                logout(request)
                return _redirect(reverse("login") + "?mfa_expired=1")
            if view_name in _CHALLENGE_ALLOWED:
                return None
            url = reverse("accounts:mfa-challenge")
            if request.method == "GET":
                url += "?next=" + quote(request.get_full_path(), safe="")
            return _redirect(url)

        if getattr(settings, "MFA_REQUIRED", False) and not user.mfa_enabled:
            if view_name in _ENROLL_ALLOWED:
                return None
            url = reverse("accounts:security")
            if request.method == "GET":
                url += "?next=" + quote(request.get_full_path(), safe="")
            return _redirect(url)

        return None
