"""Independent Care Bridge configuration; local development uses SQLite."""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)


def flag(name, default=False):
    return os.environ.get(name, "1" if default else "0") == "1"


SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if len(SECRET_KEY) < 32:
    raise ImproperlyConfigured("Run python scripts/setup_local.py to create local settings.")
DEBUG = flag("DJANGO_DEBUG")
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accounts",
    "care",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "config.admin_security.OwnerLoginThrottleMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "config.middleware.PrivateHeadersMiddleware",
    # Last, so PrivateHeadersMiddleware still wraps its redirects.
    "accounts.middleware.MfaMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"
if os.environ.get("DATABASE_ENGINE", "sqlite") == "postgresql":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("DB_NAME", "locumbridge"),
            "USER": os.environ.get("DB_USER", ""),
            "PASSWORD": os.environ.get("DB_PASSWORD", ""),
            "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
            "PORT": os.environ.get("DB_PORT", "5432"),
            "CONN_MAX_AGE": 0,
        }
    }
else:
    if not DEBUG:
        raise ImproperlyConfigured(
            "Production needs PostgreSQL; SQLite is for local development only."
        )
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }
AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "care:dashboard"
LOGOUT_REDIRECT_URL = "login"
LANGUAGE_CODE = "en-gb"
TIME_ZONE = "Africa/Lagos"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_ROOT = Path(os.environ.get("LOCUM_REPORT_ROOT", BASE_DIR / "private-reports"))
REPORT_ROOT_KEY = os.environ.get("REPORT_ROOT_KEY", "")
DATA_UPLOAD_MAX_MEMORY_SIZE = 6 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024
EMAIL_BACKEND = os.environ.get(
    "EMAIL_BACKEND",
    "django.core.mail.backends.console.EmailBackend"
    if DEBUG
    else "django.core.mail.backends.smtp.EmailBackend",
)
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "Care Bridge <no-reply@localhost>")
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = flag("EMAIL_USE_TLS", True)
EMAIL_TIMEOUT = 5
# Privacy-safe case email notifications, drained by process_tasks. Set
# NOTIFICATIONS_ENABLED=0 as a kill switch: nothing is queued or sent.
NOTIFICATIONS_ENABLED = flag("NOTIFICATIONS_ENABLED", True)


def _positive_minutes(name, default):
    try:
        value = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


# Response-time targets in minutes, by urgency: (accept-by, respond-by).
# These are service targets that drive reminders/escalation, not a promise
# that a doctor will respond in time; onsite emergency procedures always
# come first. Operators may tune them per deployment.
URGENCY_TARGETS_MINUTES = {
    "CRITICAL": (
        _positive_minutes("CRITICAL_ACCEPT_MINUTES", 10),
        _positive_minutes("CRITICAL_RESPOND_MINUTES", 30),
    ),
    "URGENT": (
        _positive_minutes("URGENT_ACCEPT_MINUTES", 30),
        _positive_minutes("URGENT_RESPOND_MINUTES", 120),
    ),
    "ROUTINE": (
        _positive_minutes("ROUTINE_ACCEPT_MINUTES", 240),
        _positive_minutes("ROUTINE_RESPOND_MINUTES", 1440),
    ),
}
SESSION_COOKIE_AGE = 1800
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_SSL_REDIRECT = not DEBUG
SECURE_HSTS_SECONDS = 0 if DEBUG else 31536000
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
CLAMAV_HOST = os.environ.get("CLAMAV_HOST", "127.0.0.1")
CLAMAV_PORT = int(os.environ.get("CLAMAV_PORT", "3310"))
CLAMAV_TIMEOUT = 5
LIVEKIT_URL = os.environ.get("LIVEKIT_URL", "")
LIVEKIT_API_URL = os.environ.get("LIVEKIT_API_URL", "")
LIVEKIT_API_KEY = os.environ.get("LIVEKIT_API_KEY", "")
LIVEKIT_API_SECRET = os.environ.get("LIVEKIT_API_SECRET", "")
LIVEKIT_EXPLICIT_ROOMS_CONFIRMED = flag("LIVEKIT_EXPLICIT_ROOMS_CONFIRMED")
# Live speech translation during video calls (Hausa/Igbo/Yoruba/Pidgin to
# English captions). Keys are server-side only. TRANSLATION_STT_PROVIDER is
# "elevenlabs" (ELEVENLABS_API_KEY) or "intron" (INTRON_API_KEY); the
# translation step uses any OpenAI-compatible chat endpoint. Without all of
# these, translation reports "not configured" and video is unaffected.
TRANSLATION_STT_PROVIDER = os.environ.get("TRANSLATION_STT_PROVIDER", "")
ELEVENLABS_API_KEY = os.environ.get("ELEVENLABS_API_KEY", "")
ELEVENLABS_STT_MODEL = os.environ.get("ELEVENLABS_STT_MODEL", "scribe_v2")
INTRON_API_KEY = os.environ.get("INTRON_API_KEY", "")
TRANSLATION_MT_BASE_URL = os.environ.get("TRANSLATION_MT_BASE_URL", "https://api.openai.com/v1")
TRANSLATION_MT_API_KEY = os.environ.get("TRANSLATION_MT_API_KEY", "")
TRANSLATION_MT_MODEL = os.environ.get("TRANSLATION_MT_MODEL", "")
TRANSLATION_TIMEOUT_SECONDS = os.environ.get("TRANSLATION_TIMEOUT_SECONDS", "25")
ACTIVATION_MAX_AGE = 24 * 60 * 60
# MFA: dedicated key (base64url-encoded 32 bytes) encrypting TOTP secrets at
# rest. It is never derived from DJANGO_SECRET_KEY or REPORT_ROOT_KEY. With
# no valid key, accounts without MFA sign in normally but enrollment/TOTP
# verification fail closed. MFA_REQUIRED=1 forces every account to enroll
# before reaching the app; it requires a valid key (fail closed at startup).
MFA_SECRET_KEY = os.environ.get("MFA_SECRET_KEY", "")
MFA_REQUIRED = flag("MFA_REQUIRED")
if MFA_REQUIRED:
    import base64 as _base64

    try:
        _mfa_key = _base64.b64decode(MFA_SECRET_KEY.encode("ascii"), altchars=b"-_", validate=True)
        if len(_mfa_key) != 32:
            raise ValueError()
    except (UnicodeError, ValueError) as exc:
        raise ImproperlyConfigured(
            "MFA_REQUIRED=1 needs MFA_SECRET_KEY set to a base64url-encoded 32-byte key."
        ) from exc
SITE_URL = os.environ.get("SITE_URL", "http://127.0.0.1:8000").rstrip("/")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"redact": {"()": "config.logging.RedactRequestProofs"}},
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "filters": ["redact"],
        }
    },
    "loggers": {
        "django": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        "django.server": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
