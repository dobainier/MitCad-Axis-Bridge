# SPDX-License-Identifier: 0BSD
"""The bridge: one MitCad instance ↔ the Rotatrix app, reconnecting both ends."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Callable

from openaxis.async_navigation_session import AsyncNavigationSession
from openaxis.client import OpenAxisClient
from openaxis.connection_manager import ConnectionManagerState, ConnectionMetadata, OpenAxisConnectionManager
from openaxis.navigation_session import compare
from openaxis.process_identity import process_id
from openaxis.types import Target

from . import __version__
from .adapter import CAMERA_URI, MitCadAdapter, MitCadView
from .commands import CommandListener
from .discovery import (Instance, choose_instance, find_cli, foreground_pid, list_instances,
                        mitcad_process_running)
from .mcp import McpClosed, McpConnection, McpError
from .status import Status

log = logging.getLogger("mitcad_axis_bridge")

CLIENT_NAME = "mitcad-axis-bridge"
POLL_INTERVAL = 0.25  # s, MitCad state for tags, focus and context changes
# MitCad works in mm; float noise below a micrometre is no camera change.
compare_camera = partial(compare, absolute=1e-4, relative=1e-9, angular=1e-7)


@dataclass
class Options:
    cli: str | None = None
    instance: str | None = None
    url: str = "ws://127.0.0.1:6607"
    lock_roll: bool | None = None
    # Keep to MitCad's rotation lock in sketches (pan and zoom only there);
    # read again at every state poll, so a change applies at once.
    lock_sketch_rotation: Callable[[], bool] | None = None


async def run(options: Options, status: Status | None = None) -> None:
    """Wait for MitCad, bridge it to Rotatrix, and start over when it closes."""
    status = status or Status()
    cli = await _wait_for_cli(options, status)
    log.info("MitCad axis bridge %s, using %s", __version__, cli)
    waiting_logged = False
    while True:
        if mitcad_process_running() is False:
            status.update(mitcad_running=False, mitcad_connected=False, rotatrix_connected=False)
            if not waiting_logged:
                log.info("Waiting for MitCad…")
                waiting_logged = True
            await asyncio.sleep(2.0)
            continue
        status.update(mitcad_running=True)
        instance = choose_instance(await list_instances(cli), options.instance, foreground_pid())
        if instance is None:
            if not waiting_logged:
                log.info("Waiting for MitCad%s…", f" instance {options.instance}" if options.instance else "")
                waiting_logged = True
            await asyncio.sleep(2.0)
            continue
        waiting_logged = False
        try:
            await run_instance(cli, instance, options, status)
        except (McpClosed, McpError, OSError, asyncio.TimeoutError) as error:
            log.warning("MitCad connection ended: %s", error)
        status.update(mitcad_connected=False, rotatrix_connected=False)
        await asyncio.sleep(1.0)


async def _wait_for_cli(options: Options, status: Status) -> Path:
    """mitcad-cli, waiting for MitCad to be installed if needed."""
    reported = False
    while True:
        try:
            cli = find_cli(options.cli)
            status.update(error=None)
            return cli
        except FileNotFoundError as error:
            if options.cli:
                raise
            if not reported:
                log.warning("%s", error)
                status.update(error="MitCad not found")
                reported = True
            await asyncio.sleep(10.0)


async def run_instance(cli: Path, instance: Instance, options: Options, status: Status) -> None:
    adapter_ref: list[MitCadAdapter] = []

    def on_notification(method: str, params: dict) -> None:
        if method == "notifications/resources/updated" and params.get("uri") == CAMERA_URI and adapter_ref:
            adapter_ref[0].camera_resource_updated()

    mcp = await McpConnection.start(
        [str(cli), "mcp", "--connect", "--instance", instance.instance],
        client_name=CLIENT_NAME, client_version=__version__, on_notification=on_notification)
    log.info("Connected to MitCad %s (process %d)", mcp.server_info.get("version", ""), instance.pid)
    status.update(mitcad_connected=True)
    view = MitCadView(mcp, options.lock_sketch_rotation)
    try:
        await view.read_state()
        await view.read_view()
        try:
            await mcp.subscribe(CAMERA_URI)
        except McpError as error:
            log.warning("No camera notifications (MitCad 0.82 or newer is needed): %s", error)

        try:
            pid = process_id(instance.pid)
        except (OSError, RuntimeError, ValueError) as error:
            # Rotatrix then routes by application name only.
            log.warning("Cannot identify MitCad's process %d (%s)", instance.pid, error)
            pid = None
        listener = CommandListener()
        client = OpenAxisClient(
            url=options.url, client_name="MitCad", listener=listener,
            target=Target(pid=pid, app="mitcad"),
            client_version=f"axis-bridge {__version__}")
        listener.client, listener.mcp = client, mcp

        adapter = MitCadAdapter(view, lock_roll=options.lock_roll)
        adapter_ref.append(adapter)
        session = AsyncNavigationSession(client, adapter, observation=adapter.observation,
                                         comparison=compare_camera, observer=adapter.on_event)
        adapter.session = session

        def metadata() -> ConnectionMetadata:
            return ConnectionMetadata(tags=view.tags(), capabilities=("navigation", "commands"),
                                      focused=view.focused())

        def on_state(state, error, delay) -> None:
            status.update(rotatrix_connected=state is ConnectionManagerState.READY)
            if state is ConnectionManagerState.READY:
                log.info("Connected to Rotatrix")
            elif state is ConnectionManagerState.RETRYING and error is not None:
                log.debug("Rotatrix not reachable (%s); retrying in %.1fs", error, delay or 0)

        manager = OpenAxisConnectionManager(client, metadata=metadata, on_state=on_state)

        async def toggle_free_camera() -> None:
            view.free_camera = not view.free_camera
            log.info("Camera mode for the next gestures: %s", "free camera" if view.free_camera else "orbit")
            if manager.state is ConnectionManagerState.READY:
                await manager.refresh_metadata()

        listener.on_free_camera_toggle = toggle_free_camera
        tasks = [asyncio.ensure_future(manager.run()),
                 asyncio.ensure_future(_poll(view, adapter, session, manager))]
        try:
            await mcp.wait_closed()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await session.close()
            await adapter.drain()
    finally:
        await mcp.close()


async def _poll(view: MitCadView, adapter: MitCadAdapter, session, manager) -> None:
    """Follow the design, the mode and the focus; cancel a gesture whose design changed."""
    sent = (view.tags(), view.focused())
    while True:
        # During a gesture the pose stream has priority: check the binding less often.
        await asyncio.sleep(1.0 if adapter.gesture_active else POLL_INTERVAL)
        generation = view.generation
        try:
            await view.read_state()
            if not adapter.gesture_active:
                await view.read_view()
        except (McpError, asyncio.TimeoutError) as error:
            log.debug("MitCad state read failed: %s", error)
            continue
        if view.generation != generation and adapter.gesture_active:
            session.context_changed()
        current = (view.tags(), view.focused())
        if current != sent and manager.state is ConnectionManagerState.READY:
            sent = current
            try:
                await manager.refresh_metadata()
            except Exception as error:
                log.debug("Metadata refresh interrupted: %s", error)
