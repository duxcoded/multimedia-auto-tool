"""Tiny UI-wide signal hub so pages stay decoupled from each other."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class UiBus(QObject):
    settings_changed = Signal(str)  # name of the Settings field that changed
    hw_caps_changed = Signal(object)  # HwCaps | None (after detection)
    hw_detect_requested = Signal()  # another page needs the caps: the Convert page detects (once) and answers
    update_available = Signal(object)  # ReleaseInfo | None
    navigate = Signal(str)  # a main_window.PAGE_NAMES entry: "download" | "convert" | "merge" | "settings" | "about"
    engines_changed = Signal()  # engines updated / installed
    engine_updates = Signal(object)  # list[str]: engines worth the red dot (force=False rule)
    quit_for_update = Signal()  # Setup launched: quit now, no confirmation dialog


_instance: UiBus | None = None


def bus() -> UiBus:
    global _instance
    if _instance is None:
        _instance = UiBus()
    return _instance
