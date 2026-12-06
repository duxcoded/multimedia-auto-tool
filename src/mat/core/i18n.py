"""Runtime-switchable translations.

* Flat JSON files ``resources/i18n/<lang>.json`` with dotted keys (``download.btn_analyze``).
* :func:`tr` returns the translated string formatted with ``**kw``; a missing key returns
  the key itself and logs a warning (once per key) so untranslated UI is visible, not fatal.
* Fallback chain: active language -> ``en`` -> key.
* :class:`Translator` is a ``QObject`` emitting ``languageChanged(str)``; every widget that
  shows text connects to it and calls its own ``retranslate()``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from PySide6.QtCore import QLocale, QObject, Signal

from mat.core import paths

log = logging.getLogger("mat.i18n")

DEFAULT_LANGUAGE = "en"
SUPPORTED = ("en", "vi")
LANGUAGE_NAMES = {"en": "English", "vi": "Tiếng Việt"}


def resolve_language(setting: str) -> str:
    """Map a settings value (``auto|en|vi``) to a concrete language code."""
    if setting in SUPPORTED:
        return setting
    sys_lang = QLocale.system().name().split("_")[0].lower()  # e.g. "vi_VN" -> "vi"
    return "vi" if sys_lang == "vi" else DEFAULT_LANGUAGE


def load_catalog(lang: str, root: Path | None = None) -> dict[str, str]:
    """Read ``<root>/<lang>.json``. Returns ``{}`` (and logs) when missing/corrupt."""
    root = root or paths.resource("i18n")
    path = root / f"{lang}.json"
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        log.error("i18n: cannot load %s: %s", path, exc)
        return {}
    if not isinstance(data, dict):
        log.error("i18n: %s is not a JSON object", path)
        return {}
    return {str(k): str(v) for k, v in data.items()}


class Translator(QObject):
    """Holds the active catalog. Use the module-level :func:`translator` singleton."""

    languageChanged = Signal(str)  # new language code

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lang = DEFAULT_LANGUAGE
        self._catalog: dict[str, str] = {}
        self._fallback: dict[str, str] = {}
        self._missing: set[str] = set()
        self._root: Path | None = None

    # -- state ---------------------------------------------------------------
    @property
    def language(self) -> str:
        return self._lang

    def available(self) -> list[str]:
        return list(SUPPORTED)

    def load(self, lang: str, root: Path | None = None) -> None:
        """Load *lang* (falls back to ``en`` if unsupported) and emit ``languageChanged``."""
        if lang not in SUPPORTED:
            log.warning("i18n: unsupported language %r, using %s", lang, DEFAULT_LANGUAGE)
            lang = DEFAULT_LANGUAGE
        self._root = root
        if not self._fallback or root is not None:
            self._fallback = load_catalog(DEFAULT_LANGUAGE, root)
        self._catalog = self._fallback if lang == DEFAULT_LANGUAGE else load_catalog(lang, root)
        self._lang = lang
        self._missing.clear()
        log.info("i18n: language set to %s (%d keys)", lang, len(self._catalog))
        self.languageChanged.emit(lang)

    # -- lookup --------------------------------------------------------------
    def has(self, key: str) -> bool:
        return key in self._catalog or key in self._fallback

    def tr(self, key: str, **kw: object) -> str:
        text = self._catalog.get(key)
        if text is None:
            text = self._fallback.get(key)
            if text is None:
                if key not in self._missing:
                    self._missing.add(key)
                    log.warning("i18n: missing key %r (lang=%s)", key, self._lang)
                return key
        if not kw:
            return text
        try:
            return text.format(**kw)
        except (KeyError, IndexError, ValueError) as exc:
            log.warning("i18n: bad placeholders for %r: %s", key, exc)
            return text


_instance: Translator | None = None


def translator() -> Translator:
    """Process-wide translator (created on first use, no QApplication required)."""
    global _instance
    if _instance is None:
        _instance = Translator()
    return _instance


def tr(key: str, **kw: object) -> str:
    """Shortcut for ``translator().tr(key, **kw)``."""
    return translator().tr(key, **kw)
