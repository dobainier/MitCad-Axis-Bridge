# SPDX-License-Identifier: 0BSD
"""The tray application's logic, with a stand-in for pystray (no desktop needed)."""
from __future__ import annotations

import asyncio
import sys
import time
import types

import pytest

from mitcad_axis_bridge import desktop
from mitcad_axis_bridge.status import Status


class FakeIcon:
    def __init__(self, name, icon, title, menu):
        self.name, self.icon, self.title, self.menu = name, icon, title, menu
        self.visible = False
        self.notes = []
        self.stopped = False

    def update_menu(self):
        pass

    def notify(self, message, title=None):
        self.notes.append(message)

    def run(self, setup=None):
        if setup:
            setup(self)

    def stop(self):
        self.stopped = True


class FakeItem:
    def __init__(self, text, action=None, **options):
        self.text, self.action, self.options = text, action, options

    def label(self):
        return self.text(self) if callable(self.text) else self.text


class FakeMenu:
    SEPARATOR = object()

    def __init__(self, *items):
        self.items = items


@pytest.fixture
def fake_pystray(monkeypatch):
    module = types.ModuleType("pystray")
    module.Icon, module.MenuItem, module.Menu = FakeIcon, FakeItem, FakeMenu
    monkeypatch.setitem(sys.modules, "pystray", module)
    return module


@pytest.fixture
def settings(tmp_path):
    return desktop.Settings(tmp_path / "settings.json")


class IdleBridge:
    def __init__(self):
        self.stopped = False

    def stop(self, timeout=5.0):
        self.stopped = True


def labels(tray):
    return [item.label() for item in tray.icon.menu.items if isinstance(item, FakeItem)]


def test_the_icon_shows_the_state_of_mitcad_and_rotatrix(fake_pystray, settings):
    from mitcad_axis_bridge import icon as icons
    from mitcad_axis_bridge.app import Tray
    status = Status()
    tray = Tray(status, IdleBridge(), settings, "en")
    tray.run()
    assert tray.icon.visible  # always shown, grey while MitCad is closed
    assert "MitCad: not running" in labels(tray)
    assert tray._image(status.get()).getpixel((32, 32))[:3] == icons.GREY

    status.update(mitcad_running=True)
    assert "MitCad: starting…" in labels(tray)
    status.update(mitcad_connected=True)
    assert tray.icon.icon == tray._image(status.get())
    assert tray._image(status.get()).getpixel((32, 32))[:3] == icons.AMBER
    status.update(rotatrix_connected=True)
    assert "Rotatrix: connected" in labels(tray)
    assert tray._image(status.get()).getpixel((32, 32))[:3] == icons.GREEN

    status.update(mitcad_running=False, mitcad_connected=False, rotatrix_connected=False)
    assert tray.icon.visible and "MitCad: not running" in labels(tray)


@pytest.mark.parametrize("announce, language, expected", [
    ("installed", "en", "Installed successfully (version"),
    ("installed", "fr", "Installé avec succès (version"),
    ("updated", "fr", "Mis à jour en version"),
])
def test_an_installation_or_update_is_announced(fake_pystray, settings, monkeypatch, announce, language, expected):
    from mitcad_axis_bridge import __version__, app
    monkeypatch.setattr(app, "NOTIFY_DELAY", 0.0)
    tray = app.Tray(Status(), IdleBridge(), settings, language, announce)
    tray.run()
    deadline = time.monotonic() + 2
    while not tray.icon.notes and time.monotonic() < deadline:
        time.sleep(0.01)
    assert tray.icon.notes and tray.icon.notes[0].startswith(expected) and __version__ in tray.icon.notes[0]


def test_a_plain_start_announces_nothing(fake_pystray, settings):
    from mitcad_axis_bridge.app import Tray
    tray = Tray(Status(), IdleBridge(), settings, "en")
    tray.run()
    time.sleep(0.05)
    assert tray.icon.notes == []


def test_quit_stops_the_bridge_and_the_icon(fake_pystray, settings):
    from mitcad_axis_bridge.app import Tray
    bridge = IdleBridge()
    tray = Tray(Status(), bridge, settings, "en")
    quit_item = next(i for i in tray.icon.menu.items if isinstance(i, FakeItem) and i.text == "Quit")
    quit_item.action()
    assert bridge.stopped and tray.icon.stopped


def test_the_bridge_thread_stops_cleanly(monkeypatch):
    from mitcad_axis_bridge import app, bridge
    started, cancelled = [], []

    async def fake_run(options, status):
        started.append(True)
        status.update(mitcad_running=True)
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(bridge, "run", fake_run)
    status = Status()
    thread = app.BridgeThread(status)
    thread.start()
    deadline = time.monotonic() + 3
    while not started and time.monotonic() < deadline:
        time.sleep(0.01)
    thread.stop(timeout=3)
    assert started and cancelled and status.get().mitcad_running
    assert not thread._thread.is_alive()


def test_the_sketch_lock_toggle_is_saved(fake_pystray, tmp_path):
    from mitcad_axis_bridge import app
    settings = desktop.Settings(tmp_path / "settings.json")
    tray = app.Tray(Status(), IdleBridge(), settings, "fr")
    assert "Bloquer la rotation dans les esquisses" in labels(tray)
    assert not app.lock_sketch_rotation(settings)
    tray._toggle_lock_sketch()
    assert app.lock_sketch_rotation(desktop.Settings(tmp_path / "settings.json"))
    tray._toggle_lock_sketch()
    assert not app.lock_sketch_rotation(settings)


def test_settings_survive_a_restart(tmp_path):
    first = desktop.Settings(tmp_path / "settings.json")
    first.set("first_run_done", True)
    assert desktop.Settings(tmp_path / "settings.json").get("first_run_done") is True


def test_the_executable_icon_can_be_written(tmp_path):
    from mitcad_axis_bridge import icon
    path = tmp_path / "icon.ico"
    icon.save_ico(str(path))
    assert path.stat().st_size > 1000


def test_a_download_installs_itself_and_starts_the_installed_copy(monkeypatch):
    from mitcad_axis_bridge import app
    calls = []
    monkeypatch.setattr(desktop, "needs_install", lambda: True)
    monkeypatch.setattr(desktop, "ask_running_instance_to_quit", lambda: calls.append("quit") or True)
    monkeypatch.setattr(desktop, "install", lambda version: calls.append(("install", version)) or False)
    monkeypatch.setattr(desktop, "launch", lambda exe, *args: calls.append(("launch", args)))
    assert app.main([]) == 0
    assert calls == ["quit", ("install", app.__version__), ("launch", ("--installed",))]


def test_a_newer_download_updates(monkeypatch):
    from mitcad_axis_bridge import app
    launched = []
    monkeypatch.setattr(desktop, "needs_install", lambda: True)
    monkeypatch.setattr(desktop, "ask_running_instance_to_quit", lambda: True)
    monkeypatch.setattr(desktop, "install", lambda version: True)
    monkeypatch.setattr(desktop, "launch", lambda exe, *args: launched.append(args))
    app.main([])
    assert launched == [("--updated",)]


def test_an_update_waits_for_the_running_bridge(monkeypatch):
    from mitcad_axis_bridge import app
    shown = []
    monkeypatch.setattr(desktop, "needs_install", lambda: True)
    monkeypatch.setattr(desktop, "ask_running_instance_to_quit", lambda: False)
    monkeypatch.setattr(desktop, "install", lambda version: pytest.fail("must not install"))
    monkeypatch.setattr(desktop, "message_box", lambda text, title=None: shown.append(text))
    assert app.main([]) == 1 and shown


@pytest.mark.parametrize("answer", [True, False])
def test_uninstall_asks_first(monkeypatch, answer):
    from mitcad_axis_bridge import app
    done = []
    monkeypatch.setattr(desktop, "ask_yes_no", lambda text, title=None: answer)
    monkeypatch.setattr(desktop, "ask_running_instance_to_quit", lambda: done.append("quit") or True)
    monkeypatch.setattr(desktop, "uninstall", lambda: done.append("uninstall"))
    monkeypatch.setattr(desktop, "message_box", lambda text, title=None: done.append("told"))
    assert app.main(["--uninstall"]) == 0
    assert done == (["quit", "uninstall", "told"] if answer else [])


def test_a_shortcut_path_with_an_apostrophe_is_quoted(tmp_path):
    link = tmp_path / "Start Menu" / "MitCad axis bridge.lnk"
    target = tmp_path / "O'Brien" / "mitcad-axis-bridge.exe"
    command = desktop.powershell_shortcut_command(link, target)
    assert command[:3] == ["powershell", "-NoProfile", "-NonInteractive"]
    assert "'" + str(target).replace("'", "''") + "'" in command[-1]


def test_the_install_folder_is_removed_after_exit(tmp_path):
    command = desktop.cleanup_command(tmp_path / "MitCad axis bridge")
    assert command[:2] == ["cmd", "/c"] and "rmdir /s /q" in command[2] and "MitCad axis bridge" in command[2]


def test_python_runs_need_no_install():
    assert desktop.needs_install() is False  # not the packaged executable


def test_portable_mode_does_not_install(monkeypatch, fake_pystray):
    from mitcad_axis_bridge import app
    monkeypatch.setattr(desktop, "needs_install", lambda: True)
    monkeypatch.setattr(desktop, "install", lambda version: pytest.fail("must not install"))
    monkeypatch.setattr(desktop, "claim_single_instance", lambda: False)  # stop right after the install step
    monkeypatch.setattr(desktop, "message_box", lambda text, title=None: None)
    assert app.main(["--portable"]) == 0
