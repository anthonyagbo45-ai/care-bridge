"""Live speech translation for video consultations.

Pipeline: short microphone chunks from the bedside (or doctor) browser are
transcribed by a configured speech-to-text provider (ElevenLabs Scribe or
Intron Sahara, both of which support Hausa/Igbo/Yoruba), then translated to
English by a configured OpenAI-compatible chat endpoint. Captions are
returned to the browser and relayed to the other participant over the
LiveKit data channel.

Privacy rules enforced here:
- Provider keys live only in server settings; they never reach the browser,
  URLs, or logs.
- Audio and transcripts are never persisted and never logged. The audit
  trail records only that translation was used, by whom, and in which
  language (throttled to once per ten minutes per participant/language).
- Provider error payloads are never forwarded to the client.
- Authorization is checked before the provider call and again before the
  transcript is returned, so consent withdrawal or a revoked link during
  the provider round-trip still blocks delivery. No database locks are
  held across provider I/O.
"""

import json
import secrets
import urllib.error
import urllib.request
from datetime import timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from accounts.throttles import _hit

from . import media
from .models import CaseEvent, VideoSession
from .services import authorized_case

LANGUAGES = {
    "auto": "Auto-detect",
    "ha": "Hausa",
    "ig": "Igbo",
    "yo": "Yoruba",
    "pcm": "Nigerian Pidgin",
    "en": "English",
}

# Browser MediaRecorder output types we accept, mapped to the filename
# extension providers expect. Anything else is rejected before provider I/O.
AUDIO_TYPES = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/mp4": "mp4",
    "audio/x-m4a": "m4a",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
}

MAX_AUDIO_BYTES = 2 * 1024 * 1024
MAX_PROVIDER_RESPONSE_BYTES = 1024 * 1024
MAX_TRANSCRIPT_CHARS = 4000
RATE_LIMIT = 30  # chunks per minute per participant (one per ~6s is 10)
RATE_WINDOW = 60
AUDIT_WINDOW = 600

ELEVENLABS_STT_URL = "https://api.elevenlabs.io/v1/speech-to-text"
INTRON_STT_URL = "https://infer.voice.intron.io/file/v1/upload/sync"

SETUP_MESSAGE = (
    "Live translation is not configured. The deployment owner must set a "
    "speech-to-text provider (TRANSLATION_STT_PROVIDER with ELEVENLABS_API_KEY "
    "or INTRON_API_KEY) and a translation model (TRANSLATION_MT_API_KEY and "
    "TRANSLATION_MT_MODEL). The video call itself is unaffected."
)
PROVIDER_MESSAGE = (
    "The translation provider could not process this audio. The selected "
    "language may not be supported by the configured provider. "
    "The video call itself is unaffected."
)


class TranslationError(Exception):
    """A fixed public error without provider details or credentials."""

    status = 502


class TranslationNotConfigured(TranslationError):
    status = 503


class TranslationInputError(TranslationError):
    status = 400


class TranslationRateLimited(TranslationError):
    status = 429


def _setting(name, default=""):
    return str(getattr(settings, name, default) or "").strip()


def stt_provider():
    return _setting("TRANSLATION_STT_PROVIDER").lower()


def _stt_key():
    provider = stt_provider()
    if provider == "elevenlabs":
        return _setting("ELEVENLABS_API_KEY")
    if provider == "intron":
        return _setting("INTRON_API_KEY")
    return ""


def _mt_base_url():
    return _setting("TRANSLATION_MT_BASE_URL", "https://api.openai.com/v1").rstrip("/")


def _mt_url_allowed(value):
    """HTTPS anywhere; plain HTTP only to loopback in DEBUG (local models)."""
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except (ValueError, TypeError):
        return False
    if not parsed.hostname or parsed.username or parsed.password or parsed.query:
        return False
    if parsed.scheme == "https":
        return True
    return (
        parsed.scheme == "http"
        and parsed.hostname.lower() in media.LOOPBACK_HOSTS
        and bool(getattr(settings, "DEBUG", False))
    )


def configured():
    """True only when both transcription and translation can actually run."""
    if stt_provider() not in ("elevenlabs", "intron") or not _stt_key():
        return False
    if not _setting("TRANSLATION_MT_API_KEY") or not _setting("TRANSLATION_MT_MODEL"):
        return False
    return _mt_url_allowed(_mt_base_url())


def _timeout():
    try:
        value = int(getattr(settings, "TRANSLATION_TIMEOUT_SECONDS", 25))
    except (TypeError, ValueError):
        value = 25
    return max(5, min(value, 60))


def _http_post(url, body, headers):
    """POST bytes and return (status, parsed JSON dict). Never raises provider text.

    Network failures and non-JSON bodies become TranslationError with a
    fixed message; the provider's own error payload is discarded.
    """
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=_timeout()) as response:
            status = response.status
            raw = response.read(MAX_PROVIDER_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        # Discard the provider body unread: it may echo request details.
        raise TranslationError(PROVIDER_MESSAGE) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TranslationError(PROVIDER_MESSAGE) from exc
    if len(raw) > MAX_PROVIDER_RESPONSE_BYTES:
        raise TranslationError(PROVIDER_MESSAGE)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise TranslationError(PROVIDER_MESSAGE) from exc
    if not isinstance(payload, dict):
        raise TranslationError(PROVIDER_MESSAGE)
    return status, payload


def _multipart(fields, file_field, filename, content_type, data):
    boundary = "carebridge-" + secrets.token_hex(16)
    chunks = []
    for name, value in fields.items():
        chunks.append(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
            ).encode()
        )
    chunks.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{file_field}"; '
            f'filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode()
    )
    chunks.append(data)
    chunks.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _clean_text(value):
    if not isinstance(value, str):
        return ""
    return value.strip()[:MAX_TRANSCRIPT_CHARS]


def _normalize_language(value):
    if not isinstance(value, str):
        return ""
    code = value.strip().lower().replace("_", "-").split("-")[0]
    return code if code in LANGUAGES and code != "auto" else ""


def _transcribe_elevenlabs(audio, content_type, extension, language):
    fields = {"model_id": _setting("ELEVENLABS_STT_MODEL", "scribe_v2")}
    if language != "auto":
        fields["language_code"] = language
    body, multipart_type = _multipart(fields, "file", f"chunk.{extension}", content_type, audio)
    _status, payload = _http_post(
        ELEVENLABS_STT_URL,
        body,
        {"xi-api-key": _stt_key(), "Content-Type": multipart_type},
    )
    return _clean_text(payload.get("text")), _normalize_language(payload.get("language_code"))


def _transcribe_intron(audio, content_type, extension, language):
    # Intron Sahara requires an explicit language; without one it returns an
    # empty transcript. Auto-detect is therefore not offered for this
    # provider. Field/response shape: verify against the provider's current
    # documentation (docs.voice.intron.io) before production use.
    if language == "auto":
        raise TranslationInputError(
            "Choose the spoken language: the configured provider (Intron) "
            "needs the language selected before it can transcribe."
        )
    body, multipart_type = _multipart(
        {"use_language_asr_input": language},
        "file",
        f"chunk.{extension}",
        content_type,
        audio,
    )
    _status, payload = _http_post(
        INTRON_STT_URL,
        body,
        {"Authorization": f"Bearer {_stt_key()}", "Content-Type": multipart_type},
    )
    text = _clean_text(payload.get("text") or payload.get("transcript"))
    if not text and isinstance(payload.get("data"), dict):
        text = _clean_text(payload["data"].get("text") or payload["data"].get("transcript"))
    detected = _normalize_language(payload.get("language") or payload.get("language_code"))
    return text, detected


def transcribe(audio, content_type, extension, language):
    if stt_provider() == "elevenlabs":
        return _transcribe_elevenlabs(audio, content_type, extension, language)
    return _transcribe_intron(audio, content_type, extension, language)


MT_SYSTEM_PROMPT = (
    "You translate a patient's spoken words during a medical consultation "
    "into English for the treating doctor. Translate faithfully and "
    "completely. Preserve every number, dosage, duration, body part, and "
    "symptom exactly. Do not add, omit, summarise, diagnose, or comment. "
    "If a word is unclear, give your best reading followed by [unclear]. "
    "Output only the English translation."
)


def translate_to_english(text, source_language):
    name = LANGUAGES.get(source_language, "the source language")
    payload = {
        "model": _setting("TRANSLATION_MT_MODEL"),
        "temperature": 0,
        "messages": [
            {"role": "system", "content": MT_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"Translate this {name} speech to English:\n\n{text}",
            },
        ],
    }
    _status, response = _http_post(
        f"{_mt_base_url()}/chat/completions",
        json.dumps(payload).encode(),
        {
            "Authorization": f"Bearer {_setting('TRANSLATION_MT_API_KEY')}",
            "Content-Type": "application/json",
        },
    )
    try:
        content = response["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise TranslationError(PROVIDER_MESSAGE) from exc
    english = _clean_text(content)
    if not english:
        raise TranslationError(PROVIDER_MESSAGE)
    return english


def _require_translation_case(user_id, case_id):
    """Same authorization as joining this case's video, plus a live session.

    Translation exists only inside an active call; it is not a general
    transcription service. Returns (user, case) with locks released.
    """
    with authorized_case(user_id, case_id) as (user, case, _link):
        media._require_video(case)
        session = (
            VideoSession.objects.filter(case=case, ended_at__isnull=True)
            .order_by("-created_at")
            .first()
        )
        if not session or session.created_at <= timezone.now() - timedelta(hours=1):
            raise TranslationError(
                "Join the video call first; live translation runs during the call."
            )
        return user, case


def _audit_use(user, case, language):
    """Record use once per window; never the transcript."""
    key = f"translation-audit:{case.pk}:{user.pk}:{language}"
    try:
        first = cache.add(key, 1, timeout=AUDIT_WINDOW)
    except Exception:
        first = True  # Audit even if the cache is unavailable.
    if first:
        CaseEvent.objects.create(
            case=case,
            actor=user,
            event=CaseEvent.Event.TRANSLATION_USED,
            detail=language,
        )


def translate_chunk(user_id, case_id, audio, content_type, language):
    """Transcribe one audio chunk and translate it to English.

    Returns {"language", "original", "english"}; empty strings when the
    chunk contained no recognisable speech (silence is not an error).
    """
    language = str(language or "auto").strip().lower()
    if language not in LANGUAGES:
        raise TranslationInputError("Choose a supported language.")
    base_type = str(content_type or "").split(";")[0].strip().lower()
    extension = AUDIO_TYPES.get(base_type)
    if not extension:
        raise TranslationInputError(
            "Audio must be WebM, Ogg, MP4/M4A, or WAV from the browser microphone."
        )
    if not audio:
        raise TranslationInputError("No audio was received.")
    if len(audio) > MAX_AUDIO_BYTES:
        raise TranslationInputError("Audio chunk is too large.")
    if not configured():
        raise TranslationNotConfigured(SETUP_MESSAGE)

    user, case = _require_translation_case(user_id, case_id)
    if not _hit("translation", str(user.pk), RATE_LIMIT, RATE_WINDOW):
        raise TranslationRateLimited(
            "Translation is sending too quickly. Wait a moment and continue."
        )

    # Provider I/O happens with no database locks held.
    original, detected = transcribe(audio, base_type, extension, language)
    effective = language if language != "auto" else (detected or "auto")
    if not original:
        return {"language": effective, "original": "", "english": ""}
    if effective == "en":
        english = original
    else:
        english = translate_to_english(original, effective)

    # Re-authorize before delivery: consent withdrawal, cancellation, or a
    # revoked link during the provider round-trip must block the transcript.
    user, case = _require_translation_case(user_id, case_id)
    _audit_use(user, case, effective)
    return {"language": effective, "original": original, "english": english}
