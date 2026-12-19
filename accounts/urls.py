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
    path("links/", views.links, name="links"),
    path("links/invite/", views.link_invite, name="link-invite"),
    path("links/<uuid:link_id>/<slug:action>/", views.link_action, name="link-action"),
]
