# SPDX-License-Identifier: GPL-3.0-only
"""The tray application: the bridge in the background, with an icon while MitCad runs.

The bridge runs on its own thread (asyncio); the tray icon (pystray) runs on
the main thread. Started with Windows, it waits for MitCad without a visible
icon; the icon appears when MitCad starts and goes when MitCad closes, and the
Rotatrix connection follows MitCad the same way.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
import webbrowser
from logging.handlers import RotatingFileHandler

from . import __version__, desktop
from .status import Snapshot, Status

log = logging.getLogger("mitcad_axis_bridge.app")

PROJECT_URL = "https://github.com/dobainier/MitCad-Axis-Bridge"
SHOW_AT_START = 15.0  # s, the icon shows this long after a manual start, even without MitCad

TEXT = {
    "en": {
        "mitcad_connected": "MitCad: connected",
        "mitcad_waiting": "MitCad: starting…",
        "mitcad_closed": "MitCad: not running",
        "mitcad_missing": "MitCad: not installed",
        "rotatrix_connected": "Rotatrix: connected",
        "rotatrix_waiting": "Rotatrix: waiting for the Rotatrix app",
        "open_log": "Open the log",
        "autostart": "Start with Windows",
        "help": "Help",
        "quit": "Quit",
        "running": "The bridge is running. Its icon shows while MitCad is open.",
        "first_run": "The bridge runs in the background and starts with Windows. "
                     "Its icon shows while MitCad is open; right-click it for the options.",
        "already": "The MitCad axis bridge is already running. Its icon shows while MitCad is open.",
    },
    "fr": {
        "mitcad_connected": "MitCad : connecté",
        "mitcad_waiting": "MitCad : démarrage…",
        "mitcad_closed": "MitCad : fermé",
        "mitcad_missing": "MitCad : non installé",
        "rotatrix_connected": "Rotatrix : connecté",
        "rotatrix_waiting": "Rotatrix : en attente de l'application Rotatrix",
        "open_log": "Ouvrir le journal",
        "autostart": "Démarrer avec Windows",
        "help": "Aide",
        "quit": "Quitter",
        "running": "Le pont fonctionne. Son icône s'affiche quand MitCad est ouvert.",
        "first_run": "Le pont tourne en arrière-plan et démarre avec Windows. "
                     "Son icône s'affiche quand MitCad est ouvert ; clic droit pour les options.",
        "already": "Le pont MitCad est déjà lancé. Son icône s'affiche quand MitCad est ouvert.",
    },
}


class BridgeThread:
    """The asyncio bridge on a background thread, restarted if it ever fails."""

    def __init__(self, status: Status):
        self.status = status
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._thread = threading.Thread(target=self._main, name="bridge", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _main(self) -> None:
        from .bridge import Options, run

        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)

        async def supervise():
            while True:
                try:
                    await run(Options(), self.status)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("The bridge stopped; restarting in 5 s")
                    self.status.update(mitcad_connected=False, rotatrix_connected=False)
                    await asyncio.sleep(5.0)

        self._task = self._loop.create_task(supervise())
        try:
            self._loop.run_until_complete(self._task)
        except asyncio.CancelledError:
            pass
        finally:
            self._loop.run_until_complete(self._loop.shutdown_asyncgens())
            self._loop.close()

    def stop(self, timeout: float = 5.0) -> None:
        """Close the MitCad and Rotatrix connections, then end the thread."""
        if self._loop is not None and self._task is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._task.cancel)
        self._thread.join(timeout)


class Tray:
    def __init__(self, status: Status, bridge: BridgeThread, settings: desktop.Settings,
                 autostarted: bool, language: str):
        import pystray

        from . import icon as icons

        self.pystray, self.icons = pystray, icons
        self.status, self.bridge, self.settings = status, bridge, settings
        self.text = TEXT[language]
        self.started = time.monotonic()
        self.show_at_start = not autostarted
        self._images = {}
        item = pystray.MenuItem
        self.icon = pystray.Icon(
            "mitcad-axis-bridge", self._image(status.get()), desktop.APP_NAME,
            menu=pystray.Menu(
                item(f"{desktop.APP_NAME} {__version__}", None, enabled=False),
                item(lambda _: self._mitcad_line(), None, enabled=False),
                item(lambda _: self._rotatrix_line(), None, enabled=False),
                pystray.Menu.SEPARATOR,
                item(self.text["open_log"], self._open_log),
                item(self.text["autostart"], self._toggle_autostart,
                     checked=lambda _: desktop.autostart_enabled(),
                     visible=desktop.autostart_supported()),
                item(self.text["help"], lambda: webbrowser.open(PROJECT_URL)),
                pystray.Menu.SEPARATOR,
                item(self.text["quit"], self._quit),
            ))
        status.subscribe(self._on_status)

    def _image(self, snapshot: Snapshot):
        colour = (self.icons.GREEN if snapshot.mitcad_connected and snapshot.rotatrix_connected
                  else self.icons.AMBER if snapshot.mitcad_connected else self.icons.GREY)
        if colour not in self._images:
            self._images[colour] = self.icons.draw(colour)
        return self._images[colour]

    def _mitcad_line(self) -> str:
        s = self.status.get()
        if s.error:
            return self.text["mitcad_missing"]
        if s.mitcad_connected:
            return self.text["mitcad_connected"]
        return self.text["mitcad_waiting"] if s.mitcad_running else self.text["mitcad_closed"]

    def _rotatrix_line(self) -> str:
        s = self.status.get()
        return self.text["rotatrix_connected"] if s.rotatrix_connected else self.text["rotatrix_waiting"]

    def _wanted_visible(self, snapshot: Snapshot) -> bool:
        if snapshot.mitcad_running or snapshot.mitcad_connected or snapshot.error:
            return True
        return self.show_at_start and time.monotonic() - self.started < SHOW_AT_START

    def _on_status(self, snapshot: Snapshot) -> None:
        try:
            self.icon.icon = self._image(snapshot)
            self.icon.title = f"{desktop.APP_NAME}\n{self._mitcad_line()}\n{self._rotatrix_line()}"
            self.icon.visible = self._wanted_visible(snapshot)
            self.icon.update_menu()
        except Exception:
            log.debug("Tray update failed", exc_info=True)

    def _setup(self, icon) -> None:
        icon.visible = self._wanted_visible(self.status.get())
        if icon.visible:
            first = self.settings.get("first_run_done") is None
            try:
                icon.notify(self.text["first_run" if first else "running"], desktop.APP_NAME)
            except Exception:
                pass
        self.settings.set("first_run_done", True)
        # Hide the start-up icon once its time is over, if MitCad is still closed.
        timer = threading.Timer(SHOW_AT_START + 0.5, lambda: self._on_status(self.status.get()))
        timer.daemon = True
        timer.start()

    def _open_log(self, *_) -> None:
        desktop.open_path(desktop.log_path())

    def _toggle_autostart(self, *_) -> None:
        desktop.set_autostart(not desktop.autostart_enabled())

    def _quit(self, *_) -> None:
        log.info("Quit from the tray menu")
        self.icon.visible = False
        self.bridge.stop()
        self.icon.stop()

    def run(self) -> None:
        self.icon.run(setup=self._setup)


def _setup_logging() -> None:
    handler = RotatingFileHandler(desktop.log_path(), maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    if sys.stderr is not None and not desktop.is_frozen():
        root.addHandler(logging.StreamHandler())


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    autostarted = desktop.AUTOSTART_ARGUMENT in argv
    language = desktop.user_language()
    if not desktop.claim_single_instance():
        if not autostarted:
            desktop.message_box(TEXT[language]["already"])
        return 0
    _setup_logging()
    log.info("%s %s started%s", desktop.APP_NAME, __version__, " with Windows" if autostarted else "")
    settings = desktop.Settings()
    if settings.get("autostart_offered") is None:
        # Opening and closing with MitCad needs the bridge to wait in the background.
        desktop.set_autostart(True)
        settings.set("autostart_offered", True)

    status = Status()
    bridge = BridgeThread(status)
    tray = Tray(status, bridge, settings, autostarted, language)
    bridge.start()
    try:
        tray.run()
    finally:
        bridge.stop()
    log.info("%s stopped", desktop.APP_NAME)
    return 0


if __name__ == "__main__":
    sys.exit(main())
