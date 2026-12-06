# SPDX-License-Identifier: GPL-3.0-only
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


def test_the_icon_follows_mitcad_and_rotatrix(fake_pystray, settings):
    from mitcad_axis_bridge import icon as icons
    from mitcad_axis_bridge.app import Tray
    status = Status()
    tray = Tray(status, IdleBridge(), settings, autostarted=True, language="en")
    tray.run()
    assert not tray.icon.visible  # started with Windows, MitCad closed: no icon
    assert "MitCad: not running" in labels(tray)

    status.update(mitcad_running=True)
    assert tray.icon.visible and "MitCad: starting…" in labels(tray)
    status.update(mitcad_connected=True)
    assert tray.icon.icon == tray._image(status.get())
    assert tray._image(status.get()).getpixel((32, 32))[:3] == icons.AMBER
    status.update(rotatrix_connected=True)
    assert "Rotatrix: connected" in labels(tray)
    assert tray._image(status.get()).getpixel((32, 32))[:3] == icons.GREEN

    status.update(mitcad_running=False, mitcad_connected=False, rotatrix_connected=False)
    assert not tray.icon.visible  # MitCad closed: the icon goes


def test_a_manual_start_shows_the_icon_and_says_so_once(fake_pystray, settings):
    from mitcad_axis_bridge.app import Tray
    tray = Tray(Status(), IdleBridge(), settings, autostarted=False, language="fr")
    tray.run()
    assert tray.icon.visible and "démarre avec Windows" in tray.icon.notes[0]
    again = Tray(Status(), IdleBridge(), settings, autostarted=False, language="fr")
    again.run()
    assert "Le pont fonctionne" in again.icon.notes[0]


def test_quit_stops_the_bridge_and_the_icon(fake_pystray, settings):
    from mitcad_axis_bridge.app import Tray
    bridge = IdleBridge()
    tray = Tray(Status(), bridge, settings, autostarted=False, language="en")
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


def test_settings_survive_a_restart(tmp_path):
    first = desktop.Settings(tmp_path / "settings.json")
    first.set("first_run_done", True)
    assert desktop.Settings(tmp_path / "settings.json").get("first_run_done") is True


def test_the_executable_icon_can_be_written(tmp_path):
    from mitcad_axis_bridge import icon
    path = tmp_path / "icon.ico"
    icon.save_ico(str(path))
    assert path.stat().st_size > 1000
