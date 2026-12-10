# SPDX-License-Identifier: 0BSD
"""The tray application: the bridge in the background, with an icon near the clock.

The bridge runs on its own thread (asyncio); the tray icon (pystray) runs on
the main thread. Started with Windows, it waits for MitCad (a grey ball),
connects while MitCad runs, and lets Rotatrix go when MitCad closes.

The downloaded executable installs itself on its first run (see
``desktop.install``); ``--uninstall`` removes it, as Windows' installed apps
list does.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
import webbrowser
from logging.handlers import RotatingFileHandler

from . import __version__, desktop
from .status import Snapshot, Status

log = logging.getLogger("mitcad_axis_bridge.app")

PROJECT_URL = desktop.PROJECT_URL
NOTIFY_DELAY = 1.5  # s, after the icon appears: Windows drops a balloon sent at once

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
        "lock_sketch": "Lock rotation in sketches",
        "help": "Help",
        "uninstall": "Uninstall…",
        "quit": "Quit",
        "installed": "Installed successfully (version {version}). It starts with Windows and connects "
                     "while MitCad is open. Right-click this icon for the options.",
        "updated": "Updated to version {version}.",
        "already": "The MitCad axis bridge is already running: its icon is near the clock.",
        "close_first": "The MitCad axis bridge that is running could not be stopped. "
                       "Quit it from its icon's menu, then run this file again.",
        "confirm_uninstall": "Uninstall the MitCad axis bridge? Its settings and log are removed too.",
        "uninstalled": "The MitCad axis bridge is uninstalled.",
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
        "lock_sketch": "Bloquer la rotation dans les esquisses",
        "help": "Aide",
        "uninstall": "Désinstaller…",
        "quit": "Quitter",
        "installed": "Installé avec succès (version {version}). Il démarre avec Windows et se connecte "
                     "quand MitCad est ouvert. Clic droit sur cette icône pour les options.",
        "updated": "Mis à jour en version {version}.",
        "already": "Le pont MitCad est déjà lancé : son icône est près de l'horloge.",
        "close_first": "Le pont MitCad déjà lancé n'a pas pu être arrêté. "
                       "Quitte-le depuis le menu de son icône, puis relance ce fichier.",
        "confirm_uninstall": "Désinstaller le pont MitCad ? Ses réglages et son journal sont supprimés aussi.",
        "uninstalled": "Le pont MitCad est désinstallé.",
    },
}


LOCK_SKETCH_SETTING = "lock_sketch_rotation"


def lock_sketch_rotation(settings: desktop.Settings) -> bool:
    """Whether the bridge keeps to MitCad's rotation lock in sketches (off by default)."""
    return bool(settings.get(LOCK_SKETCH_SETTING, False))


class BridgeThread:
    """The asyncio bridge on a background thread, restarted if it ever fails."""

    def __init__(self, status: Status, lock_sketch_rotation=None):
        self.status = status
        self.lock_sketch_rotation = lock_sketch_rotation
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
                    await run(Options(lock_sketch_rotation=self.lock_sketch_rotation), self.status)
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
                 language: str, announce: str | None = None):
        import pystray

        from . import icon as icons

        self.pystray, self.icons = pystray, icons
        self.status, self.bridge, self.settings = status, bridge, settings
        self.text = TEXT[language]
        self.announce = announce  # "installed" or "updated": say it once the icon shows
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
                item(self.text["lock_sketch"], self._toggle_lock_sketch,
                     checked=lambda _: lock_sketch_rotation(self.settings)),
                item(self.text["help"], lambda: webbrowser.open(PROJECT_URL)),
                item(self.text["uninstall"], self._uninstall, visible=desktop.is_installed() and desktop.is_frozen()),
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

    def _on_status(self, snapshot: Snapshot) -> None:
        try:
            self.icon.icon = self._image(snapshot)
            self.icon.title = f"{desktop.APP_NAME}\n{self._mitcad_line()}\n{self._rotatrix_line()}"
            self.icon.update_menu()
        except Exception:
            log.debug("Tray update failed", exc_info=True)

    def _setup(self, icon) -> None:
        icon.visible = True
        desktop.wait_for_quit_request(self._quit)
        if self.announce:
            message = self.text[self.announce].format(version=__version__)
            timer = threading.Timer(NOTIFY_DELAY, lambda: self._notify(message))
            timer.daemon = True
            timer.start()

    def _notify(self, message: str) -> None:
        try:
            self.icon.notify(message, desktop.APP_NAME)
        except Exception:
            log.debug("Notification failed", exc_info=True)

    def _open_log(self, *_) -> None:
        desktop.open_path(desktop.log_path())

    def _toggle_lock_sketch(self, *_) -> None:
        self.settings.set(LOCK_SKETCH_SETTING, not lock_sketch_rotation(self.settings))

    def _toggle_autostart(self, *_) -> None:
        desktop.set_autostart(not desktop.autostart_enabled())

    def _quit(self, *_) -> None:
        log.info("Quitting")
        self.icon.visible = False
        self.bridge.stop()
        self.icon.stop()

    def _uninstall(self, *_) -> None:
        if not desktop.ask_yes_no(self.text["confirm_uninstall"]):
            return
        log.info("Uninstalling from the tray menu")
        self.icon.visible = False
        self.bridge.stop()
        desktop.uninstall()
        desktop.message_box(self.text["uninstalled"])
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
    text = TEXT[desktop.user_language()]

    if "--uninstall" in argv:  # from Windows' installed apps
        if not desktop.ask_yes_no(text["confirm_uninstall"]):
            return 0
        desktop.ask_running_instance_to_quit()
        desktop.uninstall()
        desktop.message_box(text["uninstalled"])
        return 0

    # A downloaded executable installs itself, or updates the installed one;
    # --portable runs it where it is (for a launcher that manages the files).
    if desktop.needs_install() and "--portable" not in argv:
        if not desktop.ask_running_instance_to_quit():
            desktop.message_box(text["close_first"])
            return 1
        updated = desktop.install(__version__)
        desktop.launch(desktop.installed_exe(), "--updated" if updated else "--installed")
        return 0

    autostarted = desktop.AUTOSTART_ARGUMENT in argv
    if not desktop.claim_single_instance():
        if not autostarted:
            desktop.message_box(text["already"])
        return 0
    _setup_logging()
    log.info("%s %s started%s", desktop.APP_NAME, __version__, " with Windows" if autostarted else "")
    announce = "installed" if "--installed" in argv else "updated" if "--updated" in argv else None

    status = Status()
    settings = desktop.Settings()
    bridge = BridgeThread(status, lambda: lock_sketch_rotation(settings))
    tray = Tray(status, bridge, settings, desktop.user_language(), announce)
    bridge.start()
    try:
        tray.run()
    finally:
        bridge.stop()
    log.info("%s stopped", desktop.APP_NAME)
    return 0


if __name__ == "__main__":
    sys.exit(main())
