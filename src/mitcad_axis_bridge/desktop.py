# SPDX-License-Identifier: GPL-3.0-only
"""Desktop integration: data folder, settings, one instance, start with Windows."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

APP_NAME = "MitCad axis bridge"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_ARGUMENT = "--autostart"


def data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    path = base / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_path() -> Path:
    return data_dir() / "bridge.log"


class Settings:
    """A few values kept between runs, in settings.json."""

    def __init__(self, path: Path | None = None):
        self.path = path or data_dir() / "settings.json"
        try:
            self.values = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.values = {}

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value) -> None:
        self.values[key] = value
        try:
            self.path.write_text(json.dumps(self.values, indent=2), encoding="utf-8")
        except OSError:
            pass


def is_frozen() -> bool:
    """Running as the packaged executable (PyInstaller)."""
    return bool(getattr(sys, "frozen", False))


# --- one instance ------------------------------------------------------------

_mutex = None


def claim_single_instance() -> bool:
    """False when another bridge already runs for this user (Windows)."""
    global _mutex
    if sys.platform != "win32":
        return True
    import ctypes
    kernel32 = ctypes.windll.kernel32
    _mutex = kernel32.CreateMutexW(None, False, "Local\\MitCadAxisBridge")
    return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def message_box(text: str, title: str = APP_NAME) -> None:
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)  # MB_ICONINFORMATION


# --- start with Windows --------------------------------------------------------

def autostart_supported() -> bool:
    return sys.platform == "win32" and is_frozen()


def autostart_enabled() -> bool:
    if not autostart_supported():
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, APP_NAME)
        return bool(value)
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    if not autostart_supported():
        return
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, f'"{sys.executable}" {AUTOSTART_ARGUMENT}')
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except OSError:
                pass


def open_path(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(path))  # noqa: S606 - a file the bridge wrote
    else:
        import subprocess
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


def user_language() -> str:
    """'fr' for a French Windows or locale, else 'en'."""
    if sys.platform == "win32":
        try:
            import ctypes
            if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x0C:  # LANG_FRENCH
                return "fr"
        except Exception:
            pass
        return "en"
    lang = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    return "fr" if lang.lower().startswith("fr") else "en"
