# SPDX-License-Identifier: 0BSD
"""OpenAxis camera adapter backed by MitCad's live MCP tools (MitCad 0.82+).

The SDK's AsyncNavigationSession calls these coroutines on the bridge's event
loop: capture the active design, answer navigation queries lazily, stream
camera poses (``ui_camera`` with ``motion: "move"``) and settle the view once
a gesture ends (``motion: "end"``).
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Callable

from openaxis.navigation import UNAVAILABLE
from openaxis.navigation_session import WriteResult
from openaxis.types import CameraPose

from . import camera as cam
from .mcp import McpConnection

log = logging.getLogger("mitcad_axis_bridge.adapter")

CAMERA_URI = "mitcad://camera"
# Camera poses sent before MitCad has answered. MitCad applies only the latest
# pose per drawn frame, so a second pose in flight hides the reply's latency;
# a bound keeps MitCad's queue short when it draws slowly.
MAX_POSES_IN_FLIGHT = 2
PICK_FACTS = {
    "pick.cursor": ("cursor", False),
    "pick.cursor.selection": ("cursor", True),
    "pick.viewport_center": ("center", False),
    "pick.viewport_center.selection": ("center", True),
}


@dataclass(frozen=True)
class EditorState:
    """What ``ui_state`` says about the active design, for navigation."""

    document: str | None
    mode: str
    sketch_uid: str | None
    sketch_plane: dict | None
    view_locked: bool
    selection_count: int

    @classmethod
    def from_reply(cls, reply: dict) -> "EditorState":
        sketch = reply.get("sketch") or {}
        return cls(
            document=reply.get("document"),
            mode=str(reply.get("mode") or "idle"),
            sketch_uid=sketch.get("uid"),
            sketch_plane=sketch.get("plane"),
            view_locked=reply.get("view_locked") == "rotation",
            selection_count=len(reply.get("selection") or ()),
        )

    @property
    def binding(self) -> tuple:
        """What a gesture is bound to: the design, the mode and the sketch."""
        return (self.document, self.mode, self.sketch_uid)


class MitCadView:
    """Cached state of the MitCad design the bridge drives."""

    def __init__(self, mcp: McpConnection, lock_sketch_rotation: Callable[[], bool] | None = None):
        self.mcp = mcp
        # MitCad locks the rotation in a sketch until Lock Rotation frees it.
        # The bridge keeps to that lock only when asked: by default the ball
        # orbits in sketches too (Look At turns back onto the sketch).
        self.lock_sketch_rotation = lock_sketch_rotation or (lambda: False)
        self.state: EditorState | None = None
        self.view: cam.ViewSnapshot | None = None
        self.generation = 0
        self.free_camera = False  # the user's camera mode preference (device button)

    async def read_state(self) -> EditorState:
        state = EditorState.from_reply(await self.mcp.call_tool("ui_state"))
        if state.mode == "sketch" and state.view_locked and not self.lock_sketch_rotation():
            state = replace(state, view_locked=False)
        if self.state is None or state.binding != self.state.binding:
            self.generation += 1
        self.state = state
        return state

    async def read_view(self) -> cam.ViewSnapshot:
        self.view = cam.snapshot_from_reply(await self.mcp.call_tool("ui_camera"))
        return self.view

    def in_2d_sketch(self, state: EditorState | None = None, view: cam.ViewSnapshot | None = None) -> bool:
        """A view restricted to pan and zoom, in orthographic: OpenAxis's viewspace.2d."""
        state, view = state or self.state, view or self.view
        return bool(state and view and state.mode == "sketch" and state.view_locked
                    and view.projection == "orthographic")

    def tags(self) -> tuple[str, ...]:
        tags = ["app.mitcad"]
        state = self.state
        if state is not None:
            tags.append("workspace.sketch" if state.mode == "sketch" else "workspace.modeling")
            if self.in_2d_sketch():
                tags.append("viewspace.2d")
        tags.append("navigation.hint.free_camera" if self.free_camera else "navigation.hint.orbit")
        return tuple(tags)

    def focused(self) -> bool | None:
        return None if self.view is None else self.view.focused


@dataclass(frozen=True)
class Context:
    generation: int
    state: EditorState
    in_2d: bool


@dataclass
class GestureReport:
    """What happened in one gesture, to explain one that moved nothing."""

    gesture_id: int
    mode: str | None = None
    pivot: bool = False
    writes: int = 0
    failed: int = 0
    rejected: int = 0
    cancelled: str | None = None
    query_error: str | None = None
    reply_ms: list[float] = field(default_factory=list)

    def reason(self) -> str:
        if self.cancelled:
            return f"the gesture was cancelled ({self.cancelled})"
        if self.query_error:
            return f"the navigation query failed ({self.query_error})"
        if self.failed:
            return f"MitCad refused the poses ({self.failed} failed)"
        if self.mode is None:
            return "Rotatrix sent no navigation mode"
        if self.mode == "orbit" and not self.pivot:
            return "Rotatrix chose no orbit pivot (nothing under the cursor or selected?)"
        if self.rejected:
            return f"{self.rejected} poses arrived for another gesture"
        return "no pose was applied"


class MitCadAdapter:
    """AsyncNavigationSession adapter (camera only)."""

    def __init__(self, view: MitCadView, *, lock_roll: bool | None = None):
        self.view = view
        self.lock_roll = lock_roll
        self.reference: cam.ViewSnapshot | None = None
        self.gesture_active = False
        self.streaming = False
        self.report: GestureReport | None = None
        self._in_flight: deque[asyncio.Task] = deque()
        self._write_error: Exception | None = None
        self._native: CameraPose | None = None
        self._settle_task: asyncio.Task | None = None
        self._reconcile_task: asyncio.Task | None = None
        self.session = None  # set by the bridge, for native_camera_changed()

    # --- context -----------------------------------------------------------

    async def capture_context(self):
        state = await self.view.read_state()
        if state.document is None:
            return None
        view = self.view.view or await self.view.read_view()
        return Context(self.view.generation, state, self.view.in_2d_sketch(state, view))

    async def is_current(self, context: Context) -> bool:
        return (not self.view.mcp.closed and context is not None
                and context.generation == self.view.generation)

    async def begin_query(self, context: Context) -> "MitCadCapture":
        view = await self.view.read_view()
        self.reference = view
        return MitCadCapture(self, context, view)

    # --- output ------------------------------------------------------------

    async def apply_camera(self, context: Context, desired, navigation, pivot) -> WriteResult:
        """Send one pose without waiting for MitCad's answer (at most 2 in flight)."""
        reference = self.reference or self.view.view
        if reference is None:
            return WriteResult(False)
        if self._write_error is not None:
            error, self._write_error = self._write_error, None
            log.warning("MitCad refused a camera pose: %s", error)
            return WriteResult(False)
        lock_rotation = context.state.view_locked and not context.in_2d
        arguments = cam.move_arguments(desired, reference, pivot, lock_rotation=lock_rotation)
        while len(self._in_flight) >= MAX_POSES_IN_FLIGHT:
            await asyncio.wait({self._in_flight[0]})
            self._reap()
        self._in_flight.append(asyncio.ensure_future(self._send_pose(arguments)))
        self.streaming = True
        if self.report is not None:
            self.report.writes += 1
        # MitCad draws the latest pose at its next frame; the realized pose is
        # not known yet, so readback stays with the camera resource.
        return WriteResult(True)

    async def _send_pose(self, arguments: dict) -> None:
        started = time.monotonic()
        try:
            await self.view.mcp.call_tool("ui_camera", arguments, timeout=2.0)
        except Exception as error:
            self._write_error = error
            if self.report is not None:
                self.report.failed += 1
            return
        if self.report is not None:
            self.report.reply_ms.append((time.monotonic() - started) * 1000.0)

    def _reap(self) -> None:
        while self._in_flight and self._in_flight[0].done():
            self._in_flight.popleft()

    async def drain(self) -> None:
        """Wait until MitCad has answered every pose sent."""
        while self._in_flight:
            await asyncio.wait(set(self._in_flight))
            self._reap()

    async def show_pivot(self, context, point) -> None:
        # MitCad has no tool to draw an external pivot marker yet.
        if self.report is not None and point is not None:
            self.report.pivot = True

    # --- reconciliation with changes made in MitCad -------------------------

    async def observation(self, context: Context):
        native, self._native = self._native, None
        return native

    def camera_resource_updated(self) -> None:
        """MitCad notified a camera change: read it during a gesture only."""
        if not self.gesture_active:
            return
        if self._reconcile_task is None or self._reconcile_task.done():
            self._reconcile_task = asyncio.ensure_future(self._read_native())

    async def _read_native(self) -> None:
        try:
            resource = await self.view.mcp.read_resource(CAMERA_URI)
        except Exception as error:
            log.debug("Camera resource read failed: %s", error)
            return
        if resource.get("own") or not self.gesture_active:
            return
        try:
            snapshot = cam.snapshot_from_reply(resource)
        except (KeyError, TypeError, ValueError):
            return
        self.reference = snapshot
        self._native = CameraPose.from_value(cam.pose_value(snapshot, self.view.in_2d_sketch(view=snapshot)))
        log.debug("Camera moved in MitCad (%s) during a gesture", resource.get("cause"))
        if self.session is not None:
            self.session.native_camera_changed()

    # --- gesture lifecycle (session observer) ---------------------------------

    def on_event(self, event: str, **values) -> None:
        report = self.report
        if event == "gesture_started":
            self.gesture_active = True
            self._write_error = None
            self.report = GestureReport(values.get("gesture_id", 0))
            if self._settle_task is not None:
                self._settle_task.cancel()
        elif event == "gesture_finished":
            self.gesture_active = False
            self._native = None
            if report is not None:
                self._log_report(report)
            if self.streaming:
                self._settle_task = asyncio.ensure_future(self._settle())
        elif report is None:
            return
        elif event == "navigation_state":
            camera = getattr(values.get("state"), "camera", None)
            report.mode = getattr(camera, "mode", None) or report.mode
            log.debug("Gesture %s: %s", report.gesture_id, report.mode)
        elif event == "output_rejected":
            report.rejected += 1
        elif event == "cancelled":
            report.cancelled = str(values.get("reason"))
        elif event == "query_failed":
            report.query_error = str(values.get("error"))

    @staticmethod
    def _log_report(report: GestureReport) -> None:
        if report.writes == 0:
            log.info("Gesture %s: the camera did not move: %s", report.gesture_id, report.reason())
            return
        replies = report.reply_ms
        if replies:
            log.info("Gesture %s (%s): %d poses sent, MitCad answered in %.1f ms on average (max %.1f)",
                     report.gesture_id, report.mode or "?", report.writes,
                     sum(replies) / len(replies), max(replies))

    async def _settle(self) -> None:
        """End MitCad's pose stream once the gesture's last pose is answered."""
        await asyncio.sleep(0.03)
        await self.drain()
        if self.gesture_active or not self.streaming:
            return
        self.streaming = False
        try:
            await self.view.mcp.call_tool("ui_camera", {"motion": "end"}, timeout=2.0)
        except Exception as error:
            log.debug("Ending the camera stream failed: %s", error)


class MitCadCapture:
    """Facts of one navigation query, resolved only when the server asks."""

    def __init__(self, adapter: MitCadAdapter, context: Context, view: cam.ViewSnapshot):
        self.adapter, self.context, self.view = adapter, context, view
        self._bounds: dict[str, object] = {}

    @property
    def mcp(self) -> McpConnection:
        return self.adapter.view.mcp

    async def initial_camera_observation(self):
        return CameraPose.from_value(cam.pose_value(self.view, self.context.in_2d))

    async def _bounds_of(self, of: str):
        if of not in self._bounds:
            if of == "selection" and self.context.state.selection_count == 0:
                self._bounds[of] = None
            else:
                reply = await self.mcp.call_tool("ui_bounds", {"of": of})
                self._bounds[of] = cam.aabb(reply.get("bounds"))
        return self._bounds[of]

    async def resolve(self, name: str):
        state, view = self.context.state, self.view
        if name == "world.orientation":
            return cam.WORLD_ORIENTATION
        if name == "camera.pose":
            return cam.pose_value(view, self.context.in_2d)
        if name == "document.id":
            return state.document or UNAVAILABLE
        if name == "viewport.aspect":
            return view.aspect if view.aspect and view.aspect > 0 else UNAVAILABLE
        if name == "viewport.cursor":
            # The SDK demos send [x, y] in normalized viewport coordinates.
            if view.cursor is None or not all(-1.0 <= c <= 1.0 for c in view.cursor):
                return UNAVAILABLE
            return [view.cursor[0], view.cursor[1]]
        if name == "camera.view_target":
            return [view.target.x, view.target.y, view.target.z]
        if name == "model.bounds":
            return await self._bounds_of("shown") or UNAVAILABLE
        if name == "selection.bounds":
            return await self._bounds_of("selection") or UNAVAILABLE
        if name == "navigation.translation_scale":
            return cam.translation_scale(await self._bounds_of("shown"), view)
        if name == "navigation.preferences":
            if self.adapter.lock_roll is None:
                return UNAVAILABLE
            return {"lock_roll": self.adapter.lock_roll}
        if name == "sketch.plane":
            return cam.sketch_plane_value(state.sketch_plane) or UNAVAILABLE
        if name in PICK_FACTS:
            where, selection = PICK_FACTS[name]
            if where == "cursor" and view.cursor is None:
                return UNAVAILABLE
            if selection and state.selection_count == 0:
                return UNAVAILABLE
            reply = await self.mcp.call_tool("ui_pick", {"at": [where], "selection": selection})
            picks = reply.get("picks") or [None]
            return cam.pick_value(picks[0]) or UNAVAILABLE
        return UNAVAILABLE
