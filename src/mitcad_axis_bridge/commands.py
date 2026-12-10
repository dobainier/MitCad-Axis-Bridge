# SPDX-License-Identifier: 0BSD
"""Device buttons → MitCad view commands, through an allowlist.

Rotatrix bindings reach the bridge as OpenAxis virtual buttons
(``openaxis_btn: N`` in the Rotatrix config); OpenAxis ``command.execute``
requests are accepted too. Only view commands are reachable: nothing a
device button sends can change the design.
"""
from __future__ import annotations

import asyncio
import logging

from openaxis.client import OpenAxisListener

log = logging.getLogger("mitcad_axis_bridge.commands")

# OpenAxis command name → MitCad command id (ui_command).
VIEW_COMMANDS = {
    "view.fit": "view.fit",
    "view.home": "view.home",
    "view.front": "view.front",
    "view.back": "view.back",
    "view.left": "view.left",
    "view.right": "view.right",
    "view.top": "view.top",
    "view.bottom": "view.bottom",
    "view.iso": "view.iso",
    "view.isometric": "view.iso",
    "view.look_at": "view.look_at",
    "view.orthographic": "view.orthographic",
    "view.perspective": "view.perspective",
    "view.perspective_orthographic_faces": "view.perspective_orthographic_faces",
}

# Bridge commands: handled here, not by MitCad.
FREE_CAMERA_TOGGLE = "mitcad.free_camera.toggle"

# Rotatrix virtual button (openaxis_btn) → command, run when the button is pressed.
VIRTUAL_BUTTONS = {
    1: FREE_CAMERA_TOGGLE,
    2: "view.fit",
    3: "view.home",
    4: "view.iso",
    5: "view.look_at",
}


class CommandListener(OpenAxisListener):
    """Ordinary OpenAxis listener: commands, buttons and server errors."""

    def __init__(self):
        self.client = None
        self.mcp = None
        self.on_free_camera_toggle = None  # coroutine function, set by the bridge
        self._buttons = 0
        self._tasks: set[asyncio.Task] = set()

    def on_request(self, request) -> bool:
        if request.method != "command.execute" or self.client is None:
            return False
        name = (request.params or {}).get("name")
        if name == FREE_CAMERA_TOGGLE and self.on_free_camera_toggle is not None:
            self._spawn(self._toggle(request.id))
            return True
        command = VIEW_COMMANDS.get(name) if isinstance(name, str) else None
        if command is None or self.mcp is None:
            log.info("Unsupported Rotatrix command: %r", name)
            self._spawn(self.client.send_response_error(
                request.id, "unsupported", f"MitCad has no command {name!r}"))
            return True
        self._spawn(self._execute(request.id, command))
        return True

    async def _execute(self, request_id: int, command: str) -> None:
        await self.client.send_response(request_id, {"accepted": True})
        await self._run(command)

    async def _toggle(self, request_id: int) -> None:
        await self.client.send_response(request_id, {"accepted": True})
        await self._run(FREE_CAMERA_TOGGLE)

    async def _run(self, command: str) -> None:
        try:
            if command == FREE_CAMERA_TOGGLE:
                if self.on_free_camera_toggle is not None:
                    await self.on_free_camera_toggle()
                return
            await self.mcp.call_tool("ui_command", {"id": command}, timeout=10.0)
            log.info("Ran %s", command)
        except Exception as error:
            log.warning("%s failed: %s", command, error)

    def on_buttons(self, value: int) -> None:
        """Run a virtual button's command when it goes down, not while it is held."""
        pressed = value & ~self._buttons
        self._buttons = value
        for number in range(1, 33):
            if pressed & (1 << (number - 1)):
                command = VIRTUAL_BUTTONS.get(number)
                if command is None:
                    log.info("Virtual button %d has no MitCad command", number)
                elif command == FREE_CAMERA_TOGGLE or self.mcp is not None:
                    log.debug("Virtual button %d: %s", number, command)
                    self._spawn(self._run(command))

    def on_error(self, code: str, message: str) -> None:
        log.warning("Rotatrix error %s: %s", code, message)

    def _spawn(self, coroutine) -> None:
        task = asyncio.ensure_future(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
