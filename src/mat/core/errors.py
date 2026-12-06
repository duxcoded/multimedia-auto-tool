"""Error types and pure classifiers that turn engine output into i18n ``error.*`` keys.

Every user-facing failure in ``mat.core`` is reported as ``(key, raw_log)`` where *key* is an
existing i18n key from ``resources/i18n/en.json`` (``error.*``) and *raw_log* is the original
engine output for the "Show details" / "Copy log" buttons.

Some keys carry placeholders (``error.engine_missing`` -> ``{name}``, ``error.output_dir`` ->
``{path}``, ``error.file_not_found`` -> ``{path}``, ``error.probe_failed`` -> ``{name}``,
``error.invalid_url`` -> ``{url}``). The values are exposed as :attr:`MatError.params` and as
``job.error_params`` on Download/Convert jobs, so the UI can call ``tr(key, **params)``.
:func:`error_text` does exactly that.

The classifiers are pure functions (text in, key out) and unit-tested against fixtures in
``tests/fixtures``.
"""

from __future__ import annotations

import re
from typing import Any

# ---- keys (must exist in en.json / vi.json) ----------------------------------

GENERIC = "error.generic"
NETWORK = "error.network"
TIMEOUT = "error.timeout"
CANCELLED = "error.cancelled"
ENGINE_MISSING = "error.engine_missing"  # {name}
ENGINE_OUTDATED = "error.engine_outdated"
BOT_CHECK = "error.bot_check"
LOGIN_REQUIRED = "error.login_required"
PRIVATE_VIDEO = "error.private_video"
GEO_BLOCKED = "error.geo_blocked"
UNSUPPORTED_URL = "error.unsupported_url"
VIDEO_UNAVAILABLE = "error.video_unavailable"
AGE_RESTRICTED = "error.age_restricted"
RATE_LIMITED = "error.rate_limited"
DISK_FULL = "error.disk_full"
OUTPUT_DIR = "error.output_dir"  # {path}
INVALID_URL = "error.invalid_url"  # {url}
FILE_NOT_FOUND = "error.file_not_found"  # {path}
PROBE_FAILED = "error.probe_failed"  # {name}
FFMPEG_FAILED = "error.ffmpeg_failed"
HW_ENCODER_FAILED = "error.hw_encoder_failed"

ALL_KEYS: frozenset[str] = frozenset(
    {
        GENERIC, NETWORK, TIMEOUT, CANCELLED, ENGINE_MISSING, ENGINE_OUTDATED, BOT_CHECK, LOGIN_REQUIRED,
        PRIVATE_VIDEO, GEO_BLOCKED, UNSUPPORTED_URL, VIDEO_UNAVAILABLE, AGE_RESTRICTED,
        RATE_LIMITED, DISK_FULL, OUTPUT_DIR, INVALID_URL, FILE_NOT_FOUND, PROBE_FAILED,
        FFMPEG_FAILED, HW_ENCODER_FAILED,
    }
)


class MatError(RuntimeError):
    """Base error: ``key`` is an i18n ``error.*`` key, ``raw_log`` the engine output."""

    def __init__(self, key: str, raw_log: str = "", **params: Any) -> None:
        super().__init__(key)
        self.key = key
        self.raw_log = raw_log
        self.params: dict[str, Any] = params


def error_text(key: str, params: dict[str, Any] | None = None) -> str:
    """Translate *key* with its placeholders (convenience for UI / scripts)."""
    from mat.core import i18n

    return i18n.tr(key, **(params or {}))


# ---- yt-dlp ------------------------------------------------------------------

# Order matters: the first rule whose pattern matches wins. Specific causes the user can act on
# (age/private/geo/unsupported/bot/login/rate limit/unavailable) come before the generic
# "engine outdated" and network rules.
_YTDLP_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (DISK_FULL, (r"no space left on device", r"errno 28\b", r"not enough space on the disk", r"winerror 112\b")),
    (
        ENGINE_MISSING,
        (
            r"ffmpeg not found",
            r"ffprobe and ffmpeg not found",
            r"ffprobe/avprobe and ffmpeg/avconv not found",
            r"ffmpeg is not installed",
            r"ffmpeg could not be found",
        ),
    ),
    (
        AGE_RESTRICTED,
        (r"sign in to confirm your age", r"age[- ]restricted", r"inappropriate for some users", r"age verification"),
    ),
    (PRIVATE_VIDEO, (r"private video", r"video is private", r"has been made private", r"this video is private")),
    (
        GEO_BLOCKED,
        (
            r"not available in your country",
            r"not made this video available in your country",
            r"geo[- ]?restrict",
            r"not available from your location",
            r"blocked it in your country",
            r"not available in your region",
        ),
    ),
    (UNSUPPORTED_URL, (r"unsupported url", r"is not a valid url", r"no suitable extractor")),
    # "Sign in to confirm you're not a bot": update yt-dlp or give cookies (own message)
    (BOT_CHECK, (r"sign in to confirm",)),
    (
        LOGIN_REQUIRED,
        (
            r"login required",
            r"log in to",
            r"you need to log in",
            r"requires? authentication",
            r"use --cookies",
            r"--cookies-from-browser",
            r"members[- ]only",
            r"available to this channel's members",
            r"registered users",
            r"this content isn't available",
            r"login_required",
            r"account is private",
        ),
    ),
    # after login: Instagram says "rate-limit reached or login required"
    (RATE_LIMITED, (r"http error 429", r"too many requests", r"rate[- ]limit")),
    (
        VIDEO_UNAVAILABLE,
        (
            r"video unavailable",
            r"video is unavailable",
            r"this video is no longer available",
            r"has been removed",
            r"http error 404",
            r"does not exist",
            r"account associated with this video has been terminated",
            r"this live event will begin",
            r"premieres in",
        ),
    ),
    # Only real "extractor broke" signs. NOT "please report this issue": yt-dlp appends it to many
    # errors (e.g. Facebook "No video found ... use --cookies ... Otherwise ... report this issue").
    (
        ENGINE_OUTDATED,
        (
            r"unable to extract",
            r"\bnsig\b",
            r"n challenge",
            r"signature extraction failed",
            r"precondition check failed",
            r"requested format is not available",
            r"http error 403",
            r"unable to decode",
        ),
    ),
    (
        NETWORK,
        (
            r"getaddrinfo failed",
            r"failed to resolve",
            r"name or service not known",
            r"temporary failure in name resolution",
            r"connection refused",
            r"connection reset",
            r"connection aborted",
            r"remote ?disconnected",
            r"network is unreachable",
            r"no route to host",
            r"timed out",
            r"urlopen error",
            r"unable to download (webpage|api page|json)",
            r"transporterror",
            r"incompleteread",
            r"ssl:",
            r"certificate_verify_failed",
            r"winerror 100(54|60|61|65)",
            r"giving up after \d+ retries",
        ),
    ),
)

_YTDLP_COMPILED = tuple((key, re.compile("|".join(pats), re.IGNORECASE)) for key, pats in _YTDLP_RULES)


def _error_lines(text: str) -> str:
    """Lines yt-dlp marks as errors; whole text when there are none."""
    lines = [ln for ln in text.splitlines() if "ERROR:" in ln or ln.lstrip().lower().startswith("error")]
    return "\n".join(lines) if lines else text


def classify_ytdlp_error(text: str) -> str:
    """Pure: yt-dlp stderr/stdout -> i18n key (see module doc). Defaults to ``error.generic``."""
    if not text or not text.strip():
        return GENERIC
    focus = _error_lines(text)
    for key, rx in _YTDLP_COMPILED:
        if rx.search(focus):
            return key
    return GENERIC


# ---- ffmpeg / ffprobe ----------------------------------------------------------

_HW_ERROR = re.compile(
    r"nvenc|nvcuda|cuda|openencodesessionex|no capable devices|no nvenc capable|"
    r"_qsv|\bqsv\b|mfx|libmfx|vpl|_amf|\bamf\b|amfrt|d3d11|dxva|"
    r"error initializing output stream|error while opening encoder|could not open encoder|"
    r"incompatible pixel format|device creation failed|driver does not support",
    re.IGNORECASE,
)


def classify_ffmpeg_error(text: str) -> str:
    """Pure: ffmpeg/ffprobe stderr -> i18n key. Defaults to ``error.ffmpeg_failed``."""
    t = text or ""
    low = t.lower()
    if re.search(r"no space left on device|not enough space on the disk|errno 28", low):
        return DISK_FULL
    if "permission denied" in low:
        return OUTPUT_DIR
    if "no such file or directory" in low:
        return FILE_NOT_FOUND
    if re.search(
        r"invalid data found when processing input|moov atom not found|could not find codec parameters",
        low,
    ) and not looks_like_hw_failure(t):
        return PROBE_FAILED
    return FFMPEG_FAILED


def looks_like_hw_failure(text: str) -> bool:
    """True if ffmpeg output points at a hardware encoder / device problem."""
    return bool(_HW_ERROR.search(text or ""))
