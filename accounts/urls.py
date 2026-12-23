from django.urls import path

from . import mfa_views, views

app_name = "accounts"

urlpatterns = [
    path("register/", views.register, name="register"),
    path("registration-done/", views.registration_done, name="registration-done"),
    path("resend/", views.resend, name="resend"),
    path("activate/<str:uid>/<str:token>/", views.activate, name="activate"),
    path("password-reset/", views.password_reset, name="password-reset"),
    path("password-reset/done/", views.password_reset_done, name="password-reset-done"),
    path(
        "password-reset/<str:uid>/<str:token>/",
        views.password_reset_confirm,
        name="password-reset-confirm",
    ),
    path("security/", mfa_views.security, name="security"),
    path(
        "security/notifications/",
        views.notification_preference,
        name="notification-preference",
    ),
    path("security/mfa/enroll/", mfa_views.mfa_enroll, name="mfa-enroll"),
    path(
        "security/mfa/enroll/confirm/",
        mfa_views.mfa_enroll_confirm,
        name="mfa-enroll-confirm",
    ),
    path("security/mfa/disable/", mfa_views.mfa_disable, name="mfa-disable"),
    path(
        "security/mfa/recovery-codes/",
        mfa_views.mfa_regenerate_recovery,
        name="mfa-regenerate-recovery",
    ),
    path("mfa/challenge/", mfa_views.mfa_challenge, name="mfa-challenge"),
    path("availability/", views.availability, name="availability"),
    path("availability/update/", views.availability_update, name="availability-update"),
    path("availability/windows/add/", views.on_call_window_add, name="on-call-window-add"),
    path(
        "availability/windows/<uuid:window_id>/delete/",
        views.on_call_window_delete,
        name="on-call-window-delete",
    ),
    path("links/", views.links, name="links"),
    path("links/invite/", views.link_invite, name="link-invite"),
    path("links/<uuid:link_id>/<slug:action>/", views.link_action, name="link-action"),
    path("care-team/", views.care_team, name="care-team"),
    path(
        "care-team/<int:worker_id>/<slug:action>/",
        views.care_worker_action,
        name="care-worker-action",
    ),
    path("nurses/", views.nurses, name="nurses"),
    path("nurses/<int:nurse_id>/<slug:action>/", views.nurse_action, name="nurse-action"),
    path("security/specialty/", views.specialty_update, name="specialty-update"),
    path("security/hospital/", views.hospital_transfer_request, name="hospital-transfer"),
    path(
        "security/hospital/cancel/",
        views.hospital_transfer_cancel,
        name="hospital-transfer-cancel",
    ),
    path(
        "care-team/transfers/<uuid:transfer_id>/<slug:action>/",
        views.hospital_transfer_decide,
        name="hospital-transfer-decide",
    ),
]
