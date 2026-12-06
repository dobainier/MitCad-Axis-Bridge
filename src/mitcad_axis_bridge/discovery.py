# SPDX-License-Identifier: GPL-3.0-only
"""Find mitcad-cli and the MitCad instance to drive."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("mitcad_axis_bridge.discovery")


# Child processes (mitcad-cli) get no console window of their own on Windows,
# where the tray application itself has none.
SUBPROCESS_FLAGS = {"creationflags": 0x08000000} if sys.platform == "win32" else {}  # CREATE_NO_WINDOW


@dataclass(frozen=True)
class Instance:
    instance: str
    pid: int


def candidate_cli_paths() -> list[Path]:
    """Where MitCad's installers put the CLI (docs/mcp.md)."""
    paths: list[Path] = []
    env = os.environ.get("MITCAD_CLI")
    if env:
        paths.append(Path(env))
    found = shutil.which("mitcad-cli")
    if found:
        paths.append(Path(found))
    if sys.platform == "win32":
        for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432")):
            if root:
                paths.append(Path(root) / "Mitcad" / "bin" / "mitcad-cli.exe")
        local = os.environ.get("LOCALAPPDATA")
        if local:
            paths.append(Path(local) / "Programs" / "Mitcad" / "bin" / "mitcad-cli.exe")
    elif sys.platform == "darwin":
        paths.append(Path("/Applications/Mitcad.app/Contents/MacOS/mitcad-cli"))
    return paths


def find_cli(explicit: str | None = None) -> Path:
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise FileNotFoundError(f"mitcad-cli not found at {path}")
        return path
    for path in candidate_cli_paths():
        if path.is_file():
            return path
    raise FileNotFoundError(
        "mitcad-cli not found: install MitCad, or give its path with --cli "
        "(or the MITCAD_CLI environment variable)")


async def list_instances(cli: Path, timeout: float = 10.0) -> list[Instance]:
    process = await asyncio.create_subprocess_exec(
        str(cli), "mcp", "--list-instances",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL, **SUBPROCESS_FLAGS)
    try:
        out, err = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return []
    if process.returncode != 0:
        text = err.decode("utf-8", "replace").strip()
        if text:
            log.debug("mitcad-cli --list-instances: %s", text)
        return []
    try:
        data = json.loads(out.decode("utf-8"))
    except ValueError:
        return []
    return [Instance(str(item["instance"]), int(item["pid"]))
            for item in data.get("instances", []) if "instance" in item and "pid" in item]


def foreground_pid() -> int | None:
    """The process that owns the foreground window (Windows only)."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        window = user32.GetForegroundWindow()
        if not window:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
        return int(pid.value) or None
    except Exception:
        return None


def choose_instance(instances: list[Instance], requested: str | None = None,
                    foreground: int | None = None) -> Instance | None:
    if not instances:
        return None
    if requested:
        return next((i for i in instances if i.instance == requested), None)
    if len(instances) == 1:
        return instances[0]
    if foreground is not None:
        match = next((i for i in instances if i.pid == foreground), None)
        if match is not None:
            return match
    log.warning("Several MitCad instances run (%s); driving %s. Use --instance to choose.",
                ", ".join(i.instance for i in instances), instances[0].instance)
    return instances[0]


MITCAD_PROCESS_NAMES = {"mitcad.exe", "mitcad"}


def mitcad_process_running() -> bool | None:
    """Whether a MitCad process runs, checked cheaply; None when unknown here.

    Windows reads a process snapshot (no child process is started), Linux
    reads /proc; elsewhere the bridge falls back to ``mitcad-cli``.
    """
    if sys.platform == "win32":
        return _windows_process_running(MITCAD_PROCESS_NAMES)
    if sys.platform.startswith("linux"):
        try:
            for entry in os.scandir("/proc"):
                if entry.name.isdigit():
                    try:
                        with open(f"/proc/{entry.name}/comm", encoding="utf-8") as comm:
                            if comm.read().strip().lower() in MITCAD_PROCESS_NAMES:
                                return True
                    except OSError:
                        continue
            return False
        except OSError:
            return None
    return None


def _windows_process_running(names: set[str]) -> bool | None:
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if snapshot in (None, wintypes.HANDLE(-1).value):
            return None
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while ok:
                if entry.szExeFile.lower() in names:
                    return True
                ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
            return False
        finally:
            kernel32.CloseHandle(snapshot)
    except Exception:
        return None
