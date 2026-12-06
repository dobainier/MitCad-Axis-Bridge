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
_kernel = None


def _kernel32():
    """kernel32 with HANDLE results (64-bit safe) and a reliable last error."""
    global _kernel
    if _kernel is None:
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        for name in ("CreateMutexW", "OpenMutexW", "CreateEventW"):
            getattr(k, name).restype = wintypes.HANDLE
        k.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        k.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        k.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        for name in ("SetEvent", "ResetEvent", "CloseHandle"):
            getattr(k, name).argtypes = [wintypes.HANDLE]
        k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        _kernel = k
    return _kernel


def claim_single_instance() -> bool:
    """False when another bridge already runs for this user (Windows)."""
    global _mutex
    if sys.platform != "win32":
        return True
    import ctypes
    _mutex = _kernel32().CreateMutexW(None, False, _MUTEX)
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def message_box(text: str, title: str = APP_NAME) -> None:
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)  # MB_ICONINFORMATION


# --- start with Windows --------------------------------------------------------

def autostart_supported() -> bool:
    return sys.platform == "win32" and is_frozen()


def _autostart_exe() -> Path:
    return installed_exe() if is_installed() else Path(sys.executable)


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
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, f'"{_autostart_exe()}" {AUTOSTART_ARGUMENT}')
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


# --- installation (Windows executable) ------------------------------------------
#
# The downloaded executable installs itself on its first run: a copy in the
# user's programs folder, a Start menu shortcut, an entry in Windows' installed
# apps (so it can be uninstalled like any program) and the start with Windows.
# Running a newer download later replaces the installed copy.

_UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\MitCadAxisBridge"
_QUIT_EVENT = "Local\\MitCadAxisBridgeQuit"
_MUTEX = "Local\\MitCadAxisBridge"
_NO_WINDOW = 0x08000000      # CREATE_NO_WINDOW
_DETACHED = 0x00000008       # DETACHED_PROCESS
EXE_NAME = "mitcad-axis-bridge.exe"
PROJECT_URL = "https://github.com/dobainier/MitCad-Axis-Bridge"


def install_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return base / "Programs" / APP_NAME


def installed_exe() -> Path:
    return install_dir() / EXE_NAME


def start_menu_shortcut() -> Path:
    base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    return base / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{APP_NAME}.lnk"


def _same_file(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def needs_install() -> bool:
    """A downloaded executable that is not the installed copy."""
    return sys.platform == "win32" and is_frozen() and not _same_file(Path(sys.executable), installed_exe())


def is_installed() -> bool:
    return installed_exe().is_file()


def instance_running() -> bool:
    if sys.platform != "win32":
        return False
    kernel32 = _kernel32()
    handle = kernel32.OpenMutexW(0x00100000, False, _MUTEX)  # SYNCHRONIZE
    if handle:
        kernel32.CloseHandle(handle)
        return True
    return False


def ask_running_instance_to_quit(timeout: float = 8.0) -> bool:
    """Ask a running bridge to quit (its tray watches an event); True once it is gone."""
    if sys.platform != "win32" or not instance_running():
        return True
    import time
    kernel32 = _kernel32()
    event = kernel32.CreateEventW(None, True, False, _QUIT_EVENT)
    kernel32.SetEvent(event)
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if not instance_running():
                time.sleep(0.5)  # let the process exit and release its file
                return True
            time.sleep(0.2)
        return False
    finally:
        kernel32.ResetEvent(event)
        kernel32.CloseHandle(event)


def wait_for_quit_request(callback) -> None:
    """Call ``callback`` (on a daemon thread) when another bridge asks this one to quit."""
    if sys.platform != "win32":
        return
    import threading
    kernel32 = _kernel32()
    event = kernel32.CreateEventW(None, True, False, _QUIT_EVENT)

    def watch():
        kernel32.WaitForSingleObject(event, 0xFFFFFFFF)  # INFINITE
        callback()

    threading.Thread(target=watch, name="quit-request", daemon=True).start()


def powershell_shortcut_command(link: Path, target: Path) -> list[str]:
    def quoted(path: Path) -> str:  # a PowerShell single-quoted string
        return "'" + str(path).replace("'", "''") + "'"
    script = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({quoted(link)}); "
              f"$s.TargetPath = {quoted(target)}; $s.WorkingDirectory = {quoted(target.parent)}; "
              f"$s.Description = '{APP_NAME}'; $s.Save()")
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]


def install(version: str) -> bool:
    """Copy this executable into place and register it. True for an update."""
    import shutil
    import subprocess
    import winreg

    updated = is_installed()
    target = installed_exe()
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(sys.executable, target)
    link = start_menu_shortcut()
    link.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(powershell_shortcut_command(link, target), creationflags=_NO_WINDOW,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _UNINSTALL_KEY) as key:
        values = {
            "DisplayName": APP_NAME,
            "DisplayVersion": version,
            "Publisher": "MitCad axis bridge contributors",
            "DisplayIcon": f"{target},0",
            "InstallLocation": str(target.parent),
            "UninstallString": f'"{target}" --uninstall',
            "URLInfoAbout": PROJECT_URL,
        }
        for name, value in values.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "EstimatedSize", 0, winreg.REG_DWORD, max(target.stat().st_size // 1024, 1))
    if not updated or autostart_enabled():
        _write_autostart(target)
    return updated


def _write_autostart(exe: Path) -> None:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, f'"{exe}" {AUTOSTART_ARGUMENT}')


def launch(exe: Path, *arguments: str) -> None:
    import subprocess
    subprocess.Popen([str(exe), *arguments], creationflags=_DETACHED, close_fds=True)


def cleanup_command(folder: Path) -> list[str]:
    """Delete the install folder a few seconds after this process has exited."""
    return ["cmd", "/c", f'ping -n 4 127.0.0.1 > nul & rmdir /s /q "{folder}"']


def uninstall() -> None:
    """Remove everything the bridge added; the files go once this process has exited."""
    import logging
    import shutil
    import subprocess
    import winreg

    for key_path, value in ((_RUN_KEY, APP_NAME),):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, value)
        except OSError:
            pass
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, _UNINSTALL_KEY)
    except OSError:
        pass
    try:
        start_menu_shortcut().unlink()
    except OSError:
        pass
    logging.shutdown()  # release the log file before its folder goes
    shutil.rmtree(data_dir(), ignore_errors=True)
    if install_dir().exists():
        subprocess.Popen(cleanup_command(install_dir()), creationflags=_NO_WINDOW | _DETACHED,
                         close_fds=True)


def ask_yes_no(text: str, title: str = APP_NAME) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    return ctypes.windll.user32.MessageBoxW(None, text, title, 0x04 | 0x20) == 6  # MB_YESNO|MB_ICONQUESTION, IDYES
