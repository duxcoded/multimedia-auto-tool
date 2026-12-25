"""Error types and pure classifiers that turn engine output into i18n ``error.*`` keys.

Every user-facing failure in ``mat.core`` is reported as ``(key, raw_log)`` where *key* is an
existing i18n key from ``resources/i18n/en.json`` (``error.*``) and *raw_log* is the original
engine output for the "Show details" / "Copy log" buttons.

Some keys carry placeholders (``error.engine_missing`` -> ``{name}``, ``error.output_dir`` ->
``{path}``, ``error.file_not_found`` -> ``{path}``, ``error.probe_failed`` -> ``{name}``,
``error.h264_failed`` -> ``{name}``, ``error.invalid_url`` -> ``{url}``, ``error.login_required_platform`` -> ``{platform}``). The values
are exposed as :attr:`MatError.params` and as ``job.error_params`` on Download/Convert jobs, so the
UI can call ``tr(key, **params)``. :func:`error_text` does exactly that.

The classifiers are pure functions (text in, key out) and unit-tested against fixtures in
``tests/fixtures``. :func:`classify_ytdlp_failure` adds the link's platform (``mat.core.platforms``)
to "sign in required" errors, so the message can say which site to sign in to.
"""

from __future__ import annotations

import re
from typing import Any

from mat.core import platforms

# ---- keys (must exist in en.json / vi.json) ----------------------------------

GENERIC = "error.generic"
NETWORK = "error.network"
CERTIFICATE = "error.certificate"  # usually antivirus / company network inspecting HTTPS
TIMEOUT = "error.timeout"
CANCELLED = "error.cancelled"
ENGINE_MISSING = "error.engine_missing"  # {name}
ENGINE_OUTDATED = "error.engine_outdated"
BOT_CHECK = "error.bot_check"
LOGIN_REQUIRED = "error.login_required"
LOGIN_REQUIRED_PLATFORM = "error.login_required_platform"  # {platform}
NO_VIDEO = "error.no_video"
PREMIUM_REQUIRED = "error.premium_required"
DRM_PROTECTED = "error.drm_protected"
HTTP_FORBIDDEN = "error.http_forbidden"
FORMAT_UNAVAILABLE = "error.format_unavailable"
SITE_CHANGED = "error.site_changed"
PRIVATE_VIDEO = "error.private_video"
GEO_BLOCKED = "error.geo_blocked"
UNSUPPORTED_URL = "error.unsupported_url"
VIDEO_UNAVAILABLE = "error.video_unavailable"
AGE_RESTRICTED = "error.age_restricted"
RATE_LIMITED = "error.rate_limited"
DISK_FULL = "error.disk_full"
OUT_OF_MEMORY = "error.out_of_memory"  # of the computer, or of what the app lets yt-dlp use
OUTPUT_DIR = "error.output_dir"  # {path}
INVALID_URL = "error.invalid_url"  # {url}
FILE_NOT_FOUND = "error.file_not_found"  # {path}
PROBE_FAILED = "error.probe_failed"  # {name}
FFMPEG_FAILED = "error.ffmpeg_failed"
HW_ENCODER_FAILED = "error.hw_encoder_failed"
H264_FAILED = "error.h264_failed"  # {name}; downloaded, but not converted to H.264

# ---- videos of a web page (mat.core.pagepick)
NO_VIDEO_ON_PAGE = "error.no_video_on_page"
PICK_GONE = "error.pick_gone"  # the chosen video is not on the page any more
PICK_REQUIRED = "error.pick_required"  # the app cannot choose for the user
PICK_LIVE = "error.pick_live"
PICK_TOO_LONG = "error.pick_too_long"  # its playlist is longer than the app reads
SCAN_UNSAFE = "error.scan_unsafe"  # the page leads into the local network, or the guard does not work
BOT_CHECK_PAGE = "error.bot_check_page"

PAGE_KEYS: frozenset[str] = frozenset(
    {NO_VIDEO_ON_PAGE, PICK_GONE, PICK_REQUIRED, PICK_LIVE, PICK_TOO_LONG, SCAN_UNSAFE, BOT_CHECK_PAGE}
)

# ---- merge page (mat.core.merger): MergePlan.errors and MergeJob failures
MERGE_TOO_FEW = "error.merge_too_few"  # {min}
MERGE_TOO_MANY = "error.merge_too_many"  # {max}
MERGE_NEED_VIDEO = "error.merge_need_video"  # {name}
MERGE_NEED_AUDIO = "error.merge_need_audio"  # {name}
MERGE_TRIM_ORDER = "error.merge_trim_order"  # {name}
MERGE_TRIM_RANGE = "error.merge_trim_range"  # {name}
MERGE_SEGMENT_SHORT = "error.merge_segment_short"  # {name}
MERGE_SEGMENT_VS_TRANSITION = "error.merge_segment_vs_transition"  # {name}
MERGE_MUSIC_START = "error.merge_music_start"  # {name}
MERGE_MUSIC_AT = "error.merge_music_at"
MERGE_OFFSET = "error.merge_offset"
MERGE_SHARE_MP4_VIDEO = "error.merge_share_mp4_video"  # {codec}
MERGE_TOO_HEAVY = "error.merge_too_heavy"  # {max}
MERGE_COMMAND_TOO_LONG = "error.merge_command_too_long"
MERGE_BAD_NAME = "error.merge_bad_name"
MERGE_BAD_OUTPUT = "error.merge_bad_output"  # joined by copying, but a stream has the wrong length

MERGE_KEYS: frozenset[str] = frozenset(
    {
        MERGE_TOO_FEW, MERGE_TOO_MANY, MERGE_NEED_VIDEO, MERGE_NEED_AUDIO, MERGE_TRIM_ORDER, MERGE_TRIM_RANGE,
        MERGE_SEGMENT_SHORT, MERGE_SEGMENT_VS_TRANSITION, MERGE_MUSIC_START, MERGE_MUSIC_AT, MERGE_OFFSET,
        MERGE_SHARE_MP4_VIDEO, MERGE_TOO_HEAVY, MERGE_COMMAND_TOO_LONG, MERGE_BAD_NAME, MERGE_BAD_OUTPUT,
    }
)

ALL_KEYS: frozenset[str] = frozenset(
    {
        GENERIC, NETWORK, CERTIFICATE, TIMEOUT, CANCELLED, ENGINE_MISSING, ENGINE_OUTDATED, BOT_CHECK, LOGIN_REQUIRED,
        LOGIN_REQUIRED_PLATFORM, NO_VIDEO, PREMIUM_REQUIRED, DRM_PROTECTED, HTTP_FORBIDDEN, FORMAT_UNAVAILABLE,
        SITE_CHANGED, PRIVATE_VIDEO, GEO_BLOCKED, UNSUPPORTED_URL, VIDEO_UNAVAILABLE,
        AGE_RESTRICTED, RATE_LIMITED, DISK_FULL, OUT_OF_MEMORY, OUTPUT_DIR, INVALID_URL, FILE_NOT_FOUND, PROBE_FAILED,
        FFMPEG_FAILED, HW_ENCODER_FAILED, H264_FAILED,
    }
) | MERGE_KEYS | PAGE_KEYS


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
    # a bundled plugin (Threads) could not read the page: an app update fixes it, a yt-dlp update does not.
    # Before ENGINE_OUTDATED, whose "unable to extract" would match too.
    (SITE_CHANGED, (r"page format changed",)),
    # a post without any video (Threads plugin, Instagram image posts, X "No video could be found in this tweet").
    # NOT Facebook's "No video found ... use --cookies": that one is a login problem.
    (NO_VIDEO, (r"post has no video", r"there is no video in this post", r"no video could be found")),
    # Vimeo embeds: "This format is DRM protected" - nothing to do, no point in retrying
    (DRM_PROTECTED, (r"\bdrm[- ]protected", r"\bis drm\b")),
    # "Sign in to confirm you're not a bot": update yt-dlp or give cookies (own message)
    (BOT_CHECK, (r"sign in to confirm",)),
    # paid tiers (Zing MP3 "The song is only for VIP accounts"); before login: same cure, clearer cause
    (
        PREMIUM_REQUIRED,
        (
            r"only for vip",
            r"\bvip (accounts?|members?|users?)\b",
            r"premium (members|subscribers|users|accounts?) only",
            r"only available (to|for) [\w ]{0,30}premium",
            r"requires? an? (premium|paid) (account|subscription|membership)",
        ),
    ),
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
            # Douyin: "Fresh cookies (not necessarily logged in) are needed" - a browser cookies file helps
            r"fresh cookies",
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
    # The selector never filters formats away (quality is only a sort preference), so this means the site
    # returned nothing downloadable. YouTube's outdated-engine case is caught by _OUTDATED_HINTS below.
    (FORMAT_UNAVAILABLE, (r"requested format (is )?not available",)),
    # The site/CDN said no (Bilibili CDN from some regions, transient TikTok). Updating yt-dlp alone
    # rarely helps, so this is not ENGINE_OUTDATED.
    (HTTP_FORBIDDEN, (r"http error 403", r"\b403: forbidden")),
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
            r"unable to decode",
        ),
    ),
    # before NETWORK, which matches the same lines ("unable to download webpage", "ssl:")
    (CERTIFICATE, (r"certificate_verify_failed", r"certificateverifyerror", r"curl: \(60\)")),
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
            r"winerror 100(54|60|61|65)",
            r"giving up after \d+ retries",
        ),
    ),
)

_YTDLP_COMPILED = tuple((key, re.compile("|".join(pats), re.IGNORECASE)) for key, pats in _YTDLP_RULES)

# Warnings that come before "Requested format is not available" / "HTTP Error 403" when the real cause is
# an outdated engine (YouTube JS challenge / signature / PO token changes). Searched in the whole output.
_OUTDATED_HINTS = re.compile(
    r"\bnsig\b|n challenge|signature extraction|only images are available|po token|\bsabr\b", re.IGNORECASE
)


# The page plugin (resources/ytdlp_plugins/mat/.../mat_page.py) ends with "MATPICK <code>: ...". Only its own error line
# counts: a title may hold the same words. "dash" comes from a check inside every extractor.
_PLUGIN_ERROR = re.compile(r"^ERROR: \[mat:page\] (?:\S+: )?MATPICK ([a-z]+): ?(.*)$", re.MULTILINE)
_DASH_ERROR = re.compile(r"^ERROR: \[[^\]\n]+\] .*MATPICK (dash): ?(.*)$", re.MULTILINE)
_PLUGIN_KEYS = {
    "guard": SCAN_UNSAFE, "blocked": SCAN_UNSAFE, "dash": SCAN_UNSAFE, "slow": TIMEOUT, "drm": DRM_PROTECTED,
    "busy": RATE_LIMITED, "net": NETWORK, "denied": HTTP_FORBIDDEN,
    "live": PICK_LIVE, "large": PICK_TOO_LONG, "gone": PICK_GONE, "notpage": PICK_GONE, "run": PICK_GONE, "key": PICK_GONE,
}
_OUT_OF_MEMORY = re.compile(r"^(?:ERROR: .*)?\bMemoryError\b|^ERROR: .*(?:cannot allocate memory|WinError (?:8|14|1455)\b)",
                            re.IGNORECASE | re.MULTILINE)
_BOT_CHECK_PAGE = re.compile(r"anti-bot|cloudflare|captcha", re.IGNORECASE)


def plugin_error(text: str) -> tuple[str, str]:
    """Pure: ``(code, rest of the line)`` of an error of the page plugin, ``("", "")`` when there is none."""
    m = _PLUGIN_ERROR.search(text) or _DASH_ERROR.search(text)
    return (m.group(1), m.group(2)) if m else ("", "")


def classify_page_error(text: str) -> str:
    """Pure: a web page of an unknown site could not be opened -> i18n key."""
    return BOT_CHECK_PAGE if _BOT_CHECK_PAGE.search(text) else classify_ytdlp_error(text)


def _error_lines(text: str) -> str:
    """Lines yt-dlp marks as errors; whole text when there are none."""
    lines = [ln for ln in text.splitlines() if "ERROR:" in ln or ln.lstrip().lower().startswith("error")]
    return "\n".join(lines) if lines else text


def classify_ytdlp_error(text: str) -> str:
    """Pure: yt-dlp stderr/stdout -> i18n key (see module doc). Defaults to ``error.generic``."""
    if not text or not text.strip():
        return GENERIC
    if _OUT_OF_MEMORY.search(text):  # often a traceback, without an error line
        return OUT_OF_MEMORY
    code, rest = plugin_error(text)
    if code == "page":
        return classify_page_error(rest) if rest else GENERIC
    if code:
        return _PLUGIN_KEYS.get(code, GENERIC)
    focus = _error_lines(text)
    for key, rx in _YTDLP_COMPILED:
        if rx.search(focus):
            if key in (FORMAT_UNAVAILABLE, HTTP_FORBIDDEN) and _OUTDATED_HINTS.search(text):
                return ENGINE_OUTDATED
            return key
    return GENERIC


def classify_ytdlp_failure(text: str, url: str = "") -> tuple[str, dict[str, Any]]:
    """Pure: like :func:`classify_ytdlp_error`, plus placeholder values for the key.

    "Sign in required" on a link whose platform is recognised becomes
    ``error.login_required_platform`` with ``{"platform": <brand name>}``; other keys get ``{}``.
    """
    key = classify_ytdlp_error(text)
    if key == HTTP_FORBIDDEN and "[generic]" in text and _BOT_CHECK_PAGE.search(_error_lines(text)):
        return BOT_CHECK_PAGE, {}
    if key == LOGIN_REQUIRED and url:
        platform = platforms.detect(url)
        if platform is not None:
            return LOGIN_REQUIRED_PLATFORM, {"platform": platform.name}
    return key, {}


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
