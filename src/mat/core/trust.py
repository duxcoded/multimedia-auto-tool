"""Root certificates for yt-dlp: certifi **plus** the Windows store.

Why both
* yt-dlp trusts only its built-in ``certifi`` list. Antivirus products and company networks that inspect
  HTTPS re-sign it with a root that exists only in the Windows store: ``CERTIFICATE_VERIFY_FAILED``.
* The Windows store alone is not enough either: Windows adds many public roots only when something asks
  for them through its own TLS code, so a fresh machine lacks roots that certifi has.

How it reaches yt-dlp (see ``ProcessTree(ca_bundle=True)`` in :mod:`mat.core.downloader`)
* ``--compat-options no-certifi`` makes yt-dlp load the Windows store and then OpenSSL's default file,
  which ``SSL_CERT_FILE`` names. curl_cffi (TikTok) reads only ``SSL_CERT_FILE``.
* Every yt-dlp process gets its own copy in its private TEMP folder, deleted with it: always fresh, and
  two running apps never share a file.

Verification stays on: this only says which roots are trusted.
"""

from __future__ import annotations

import logging
import os
import re
import ssl
from pathlib import Path

log = logging.getLogger("mat.trust")

#: yt-dlp arguments that go together with :data:`ENV_VAR`.
YTDLP_ARGS = ("--compat-options", "no-certifi")
ENV_VAR = "SSL_CERT_FILE"
BUNDLE_NAME = "ca.pem"

_PEM_RE = re.compile(r"-----BEGIN CERTIFICATE-----.+?-----END CERTIFICATE-----", re.DOTALL)


def _store(name: str) -> list[tuple[bytes, str, object]]:
    """Certificates of a Windows store (``[]`` elsewhere, or when it cannot be read)."""
    if not hasattr(ssl, "enum_certificates"):
        return []
    try:
        return list(ssl.enum_certificates(name))
    except OSError:
        log.warning("cannot read the Windows certificate store %s", name, exc_info=True)
        return []


def windows_roots() -> list[bytes]:
    """DER roots Windows trusts for TLS servers (purpose "server authentication" or "all")."""
    purpose = ssl.Purpose.SERVER_AUTH.oid
    return [
        der for der, encoding, trust in _store("ROOT")
        if encoding == "x509_asn" and (trust is True or purpose in trust)  # type: ignore[operator]
    ]


def _pem_to_ders(pem: str) -> list[bytes]:
    return [ssl.PEM_cert_to_DER_cert(block) for block in _PEM_RE.findall(pem)]


def _certifi_roots() -> list[bytes]:
    try:
        import certifi

        return _pem_to_ders(certifi.contents())
    except Exception:  # noqa: BLE001 - the Windows store still works
        log.warning("certifi list unavailable", exc_info=True)
        return []


def _user_roots() -> list[bytes]:
    """Roots of an ``SSL_CERT_FILE`` the user (or the company) already set: we replace that variable."""
    path = os.environ.get(ENV_VAR)
    if not path:
        return []
    try:
        return _pem_to_ders(Path(path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        log.warning("cannot read %s=%s", ENV_VAR, path, exc_info=True)
        return []


def _usable(der: bytes) -> bool:
    """False for a damaged certificate: a single one would make the whole file unreadable."""
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=der)
        return True
    except (ssl.SSLError, ValueError):
        return False


def bundle_pem() -> str:
    """certifi + Windows roots + the user's own file, without duplicates and Windows' Disallowed store."""
    blocked = {der for der, _encoding, _trust in _store("Disallowed")}
    certifi_roots = _certifi_roots()
    local = [*windows_roots(), *_user_roots()]
    known = set(certifi_roots)
    roots = dict.fromkeys([*certifi_roots, *(der for der in local if der in known or _usable(der))])
    return "".join(ssl.DER_cert_to_PEM_cert(der) for der in roots if der not in blocked)


def write_bundle(folder: Path) -> str | None:
    """Write the bundle to ``folder/ca.pem``. Returns the file **name**, or ``None`` if that failed.

    The child must run with *folder* as its working directory and get the bare name: curl_cffi encodes
    the path in the ANSI code page and crashes on a profile folder such as ``C:\\Users\\Người dùng``.
    """
    try:
        pem = bundle_pem()
        if not pem:
            return None
        (folder / BUNDLE_NAME).write_text(pem, encoding="ascii", newline="\n")
        return BUNDLE_NAME
    except Exception:  # noqa: BLE001 - yt-dlp then uses its own list, see without_ytdlp_args
        log.warning("cannot write the certificate bundle", exc_info=True)
        return None


def without_ytdlp_args(args: list[str]) -> list[str]:
    """Pure. The command for when there is no bundle: yt-dlp trusts its own certifi list again."""
    end = 1 + len(YTDLP_ARGS)
    return [args[0], *args[end:]] if tuple(args[1:end]) == YTDLP_ARGS else args
