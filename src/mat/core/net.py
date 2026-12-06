"""HTTP session factory shared by the updater and the build scripts.

Why this exists
* ``requests`` verifies TLS against ``certifi``'s bundle. Windows antivirus products that
  inspect HTTPS (Avast, Kaspersky, ...) and corporate proxies re-sign traffic with a root
  that lives only in the **Windows certificate store**, so certifi-based verification fails
  with ``CERTIFICATE_VERIFY_FAILED`` while browsers, ``curl`` and ``urllib`` work.
* OpenSSL's ``load_verify_locations(cafile=...)`` can hang when the bundle sits on a
  virtual drive (observed with Google Drive File Stream), which also freezes ``pip``.

:func:`session` therefore builds an ``SSLContext`` from the OS trust store
(``ssl.create_default_context()`` -> ``load_default_certs()``) and tells urllib3 not to
load any CA file. Verification stays **on**. Set ``MAT_CA_BUNDLE=<pem>`` to force a specific
bundle instead (e.g. for debugging), or ``MAT_INSECURE_TLS=1`` to disable verification
(never used by default; logged loudly).
"""

from __future__ import annotations

import logging
import os
import ssl
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from mat.core.version import app_version

log = logging.getLogger("mat.net")

DEFAULT_TIMEOUT: tuple[float, float] = (15.0, 60.0)  # (connect, read) seconds
USER_AGENT = f"MultimediaAutoTool/{app_version()} (+https://github.com/duxcoded/multimedia-auto-tool)"


class OSTrustAdapter(HTTPAdapter):
    """``HTTPAdapter`` that validates certificates against the operating-system trust store."""

    def __init__(self, *args: Any, ca_bundle: str | None = None, **kwargs: Any) -> None:
        self._ca_bundle = ca_bundle
        super().__init__(*args, **kwargs)

    def _context(self) -> ssl.SSLContext:
        if self._ca_bundle:
            return ssl.create_default_context(cafile=self._ca_bundle)
        ctx = ssl.create_default_context()  # loads the Windows / OS store
        return ctx

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        kwargs["ssl_context"] = self._context()
        super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, *args: Any, **kwargs: Any) -> Any:
        kwargs["ssl_context"] = self._context()
        return super().proxy_manager_for(*args, **kwargs)

    def cert_verify(self, conn: Any, url: str, verify: Any, cert: Any) -> None:
        super().cert_verify(conn, url, verify, cert)
        if verify is True:
            # requests just pointed urllib3 at certifi; undo that so our ssl_context decides.
            conn.ca_certs = None
            conn.ca_cert_dir = None
            conn.ca_cert_data = None


def session(retries: int = 3, backoff: float = 1.0, token: str | None = None) -> requests.Session:
    """Create a configured :class:`requests.Session`.

    * OS trust store (see module docstring), retries on connection errors / 5xx / 429.
    * ``GITHUB_TOKEN`` env (or *token*) is sent as a bearer token to lift GitHub rate limits.
    """
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    token = token or os.environ.get("GITHUB_TOKEN")
    if token:
        s.headers["Authorization"] = f"Bearer {token}"

    retry = Retry(
        total=retries,
        connect=retries,
        read=retries,
        status=retries,
        backoff_factor=backoff,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "HEAD"}),
        raise_on_status=False,
    )
    ca_bundle = os.environ.get("MAT_CA_BUNDLE") or None
    adapter = OSTrustAdapter(max_retries=retry, ca_bundle=ca_bundle)
    s.mount("https://", adapter)
    s.mount("http://", HTTPAdapter(max_retries=retry))

    if os.environ.get("MAT_INSECURE_TLS") == "1":
        log.warning("net: TLS verification DISABLED via MAT_INSECURE_TLS=1")
        s.verify = False
    return s


def get_json(url: str, s: requests.Session | None = None, timeout: tuple[float, float] = DEFAULT_TIMEOUT) -> Any:
    """GET *url* and return parsed JSON (raises :class:`requests.HTTPError` on 4xx/5xx)."""
    s = s or session()
    r = s.get(url, timeout=timeout, headers={"Accept": "application/vnd.github+json"})
    r.raise_for_status()
    return r.json()
