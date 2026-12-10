# SPDX-License-Identifier: 0BSD
"""The bridge against a fake MitCad, through the SDK's real AsyncNavigationSession.

The OpenAxis side is a fake client: it delivers what the Rotatrix app would
send (motion start, a navigation query, navigation state, pivot, poses, motion
end) and collects what the session sends back.
"""
from __future__ import annotations

import asyncio
import json
import sys

from openaxis.async_navigation_session import AsyncNavigationSession
from openaxis.navigation import NavigationQuery
from openaxis.types import (CameraNavigationState, CameraPose, ConnectionState, NavigationState,
                            Request)

from conftest import FAKE_MITCAD
from mitcad_axis_bridge import camera as cam
from mitcad_axis_bridge.adapter import CAMERA_URI, MitCadAdapter, MitCadView
from mitcad_axis_bridge.bridge import compare_camera
from mitcad_axis_bridge.commands import CommandListener
from mitcad_axis_bridge.mcp import McpConnection, McpError


class FakeClient:
    """What AsyncNavigationSession needs from OpenAxisClient."""

    def __init__(self):
        self.state = ConnectionState.DISCONNECTED
        self.sent = []
        self.listener = None
        self.responses = []

    def _attach_navigation(self, listener):
        self.listener = listener
        return lambda: None

    def _capture_navigation_sender(self):
        async def send(message):
            self.sent.append(message)
        return send

    async def send_response(self, request_id, result):
        self.responses.append((request_id, result, None))

    async def send_response_error(self, request_id, code, message=None):
        self.responses.append((request_id, None, code))


async def start_mitcad(tmp_path, adapter_ref=None):
    log = tmp_path / "calls.jsonl"

    def on_notification(method, params):
        if adapter_ref and method == "notifications/resources/updated" and params.get("uri") == CAMERA_URI:
            adapter_ref[0].camera_resource_updated()

    mcp = await McpConnection.start([sys.executable, str(FAKE_MITCAD), str(log)],
                                    client_name="test", client_version="0",
                                    on_notification=on_notification)
    return mcp, log


def calls(log, tool=None):
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    return [e for e in entries if tool is None or e["tool"] == tool]


async def until(predicate, timeout=3.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("timed out")
        await asyncio.sleep(0.01)


def query(request_id, gesture_id, values, first=None):
    params = {"gesture_id": gesture_id, "values": values}
    if first is not None:
        params["first"] = first
    return NavigationQuery.from_request(Request(id=request_id, method="navigation.query", params=params))


def test_mcp_connection_calls_tools_and_reports_errors(tmp_path):
    async def scenario():
        mcp, log = await start_mitcad(tmp_path)
        assert mcp.server_info["version"] == "0.82.0"
        state = await mcp.call_tool("ui_state")
        assert state["document"] == "D1"
        try:
            await mcp.call_tool("no_such_tool")
        except McpError as error:
            assert "unknown tool" in str(error)
        else:
            raise AssertionError("an error result must raise")
        resource = await mcp.read_resource(CAMERA_URI)
        assert resource["document"] == "D1"
        await mcp.close()
        assert mcp.closed
        assert [c["tool"] for c in calls(log)] == ["ui_state", "no_such_tool"]
    asyncio.run(scenario())


def test_a_gesture_answers_the_query_streams_poses_and_settles(tmp_path):
    async def scenario():
        adapter_ref = []
        mcp, log = await start_mitcad(tmp_path, adapter_ref)
        view = MitCadView(mcp)
        await view.read_state()
        await view.read_view()
        adapter = MitCadAdapter(view)
        adapter_ref.append(adapter)
        client = FakeClient()
        session = AsyncNavigationSession(client, adapter, observation=adapter.observation,
                                         comparison=compare_camera, observer=adapter.on_event)
        adapter.session = session
        client.state = ConnectionState.CONNECTED
        session.on_state_change(ConnectionState.CONNECTED)

        session.on_motion_start(7)
        session.on_navigation_query(query(1, 7,
            ["world.orientation", "camera.pose", "viewport.aspect", "viewport.cursor",
             "model.bounds", "selection.bounds", "document.id", "navigation.translation_scale"],
            ["pick.cursor.selection", "pick.cursor"]))
        await until(lambda: any(getattr(m, "id", None) == 1 for m in client.sent))
        response = next(m for m in client.sent if getattr(m, "id", None) == 1)
        values = response.result["values"]
        assert values["world.orientation"] == cam.WORLD_ORIENTATION
        assert values["camera.pose"]["t"] == [0.0, -200.0, 0.0] and "fov" in values["camera.pose"]
        assert values["viewport.cursor"] == [0.25, -0.5]
        assert values["model.bounds"] == {"min": [-30.0, -40.0, 0.0], "max": [30.0, 40.0, 120.0]}
        assert values["document.id"] == "D1"
        assert values["navigation.translation_scale"] > 0
        assert response.result["first"]["name"] == "pick.cursor.selection"
        assert response.result["first"]["value"]["point"] == [10.0, 5.0, 2.0]

        # Rotatrix orbits about the picked point: navigation state, pivot, then poses.
        session.on_navigation_state(NavigationState(gesture_id=7, camera=CameraNavigationState(mode="orbit")))
        session.on_camera_pivot(type("Pivot", (), {"gesture_id": 7, "point": (10.0, 5.0, 2.0)})())
        start = CameraPose.from_value(values["camera.pose"])
        for seq, x in enumerate((1.0, 2.0, 3.0), start=1):
            session.on_camera_pose(CameraPose(gesture_id=7, seq=seq, t=(x, -200.0, 0.0), r=start.r,
                                              fov=start.fov))
            await asyncio.sleep(0.02)
        await until(lambda: len(calls(log, "ui_camera")) >= 2 and any(
            c["args"].get("motion") == "move" and c["args"]["eye"][0] == 3.0 for c in calls(log, "ui_camera")))
        moves = [c["args"] for c in calls(log, "ui_camera") if c["args"].get("motion") == "move"]
        last = moves[-1]
        assert last["eye"] == [3.0, -200.0, 0.0]
        assert abs(last["target"][1] - 5.0) < 1e-9  # the target at the pivot's depth
        assert "height" not in last

        session.on_motion_end(7)
        await until(lambda: any(c["args"].get("motion") == "end" for c in calls(log, "ui_camera")))
        assert not adapter.gesture_active and not adapter.streaming
        await session.close()
        await mcp.close()
    asyncio.run(scenario())


def test_a_mouse_move_during_a_gesture_is_reported_to_rotatrix(tmp_path):
    async def scenario():
        adapter_ref = []
        mcp, log = await start_mitcad(tmp_path, adapter_ref)
        view = MitCadView(mcp)
        await view.read_state()
        await view.read_view()
        adapter = MitCadAdapter(view)
        adapter_ref.append(adapter)
        await mcp.subscribe(CAMERA_URI)
        client = FakeClient()
        session = AsyncNavigationSession(client, adapter, observation=adapter.observation,
                                         comparison=compare_camera, observer=adapter.on_event)
        adapter.session = session
        session.on_state_change(ConnectionState.CONNECTED)
        session.on_motion_start(3)
        session.on_navigation_query(query(1, 3, ["camera.pose", "world.orientation"]))
        await until(lambda: any(getattr(m, "id", None) == 1 for m in client.sent))
        session.on_navigation_state(NavigationState(gesture_id=3, camera=CameraNavigationState(mode="free_camera")))
        start = CameraPose.from_value(next(m for m in client.sent if getattr(m, "id", None) == 1)
                                      .result["values"]["camera.pose"])
        session.on_camera_pose(CameraPose(gesture_id=3, seq=1, t=(0.0, -190.0, 0.0), r=start.r, fov=start.fov))
        await until(lambda: any(c["args"].get("motion") == "move" for c in calls(log, "ui_camera")))

        # The user moves the view with the mouse while the ball is still active.
        await mcp.call_tool("test_native_move")
        await until(lambda: any(type(m).__name__ in ("CameraDelta", "CameraPose") and
                                getattr(m, "gesture_id", None) == 3 for m in client.sent))
        correction = [m for m in client.sent if type(m).__name__ in ("CameraDelta", "CameraPose")]
        assert correction, "the native change must be sent as a delta or a rebase"
        session.on_motion_end(3)
        await asyncio.sleep(0.1)
        await session.close()
        await mcp.close()
    asyncio.run(scenario())


SKETCH_S1 = {"mode": "sketch", "view_locked": "rotation", "sketch": {
    "uid": "S1", "plane": {"origin": [0, 0, 5], "normal": [0, 0, 1], "x_axis": [1, 0, 0]}}}


def test_a_sketch_orbits_by_default_despite_mitcads_rotation_lock(tmp_path):
    async def scenario():
        mcp, log = await start_mitcad(tmp_path)
        await mcp.call_tool("test_set_state", SKETCH_S1)
        await mcp.call_tool("ui_camera", {"projection": "orthographic"})
        view = MitCadView(mcp)
        state = await view.read_state()
        await view.read_view()
        assert not state.view_locked
        assert "viewspace.2d" not in view.tags() and "workspace.sketch" in view.tags()
        adapter = MitCadAdapter(view)
        context = await adapter.capture_context()
        assert not context.in_2d
        assert (await (await adapter.begin_query(context)).resolve("sketch.plane"))["origin"] == [0.0, 0.0, 5.0]
        # Asking for the lock applies at the next state read.
        locked = [True]
        view.lock_sketch_rotation = lambda: locked[0]
        assert (await view.read_state()).view_locked and "viewspace.2d" in view.tags()
        await mcp.close()
    asyncio.run(scenario())


def test_a_sketch_with_rotation_locked_is_a_2d_view(tmp_path):
    async def scenario():
        mcp, log = await start_mitcad(tmp_path)
        await mcp.call_tool("test_set_state", SKETCH_S1)
        await mcp.call_tool("ui_camera", {"projection": "orthographic"})
        view = MitCadView(mcp, lock_sketch_rotation=lambda: True)
        await view.read_state()
        await view.read_view()
        assert "viewspace.2d" in view.tags() and "workspace.sketch" in view.tags()
        adapter = MitCadAdapter(view)
        context = await adapter.capture_context()
        capture = await adapter.begin_query(context)
        pose = await capture.resolve("camera.pose")
        assert "ortho_extent" in pose
        assert (await capture.resolve("sketch.plane"))["origin"] == [0.0, 0.0, 5.0]
        # Leaving the sketch changes the binding: the gesture's context is no longer current.
        await mcp.call_tool("test_set_state", {"mode": "idle", "sketch": None, "view_locked": None})
        await view.read_state()
        assert not await adapter.is_current(context)
        await mcp.close()
    asyncio.run(scenario())


def test_device_commands_go_through_the_allowlist(tmp_path):
    async def scenario():
        mcp, log = await start_mitcad(tmp_path)
        listener = CommandListener()
        listener.client, listener.mcp = FakeClient(), mcp
        assert listener.on_request(Request(id=5, method="command.execute", params={"name": "view.fit"}))
        assert listener.on_request(Request(id=6, method="command.execute", params={"name": "model.delete"}))
        assert not listener.on_request(Request(id=7, method="something.else", params={}))
        await until(lambda: len(listener.client.responses) == 2 and calls(log, "ui_command"))
        assert (5, {"accepted": True}, None) in listener.client.responses
        assert (6, None, "unsupported") in listener.client.responses
        assert [c["args"] for c in calls(log, "ui_command")] == [{"id": "view.fit"}]
        await mcp.close()
    asyncio.run(scenario())


def test_poses_are_pipelined_but_bounded_and_kept_in_order(tmp_path):
    async def scenario():
        from mitcad_axis_bridge.adapter import MAX_POSES_IN_FLIGHT, Context
        mcp, log = await start_mitcad(tmp_path)
        await mcp.call_tool("test_set_move_delay", {"seconds": 0.05})
        view = MitCadView(mcp)
        state = await view.read_state()
        reference = await view.read_view()
        adapter = MitCadAdapter(view)
        adapter.reference = reference
        context = Context(view.generation, state, False)
        start = CameraPose.from_value(cam.pose_value(reference))
        peak = 0
        for i in range(6):
            pose = CameraPose(t=(float(i), -200.0, 0.0), r=start.r, fov=start.fov)
            result = await adapter.apply_camera(context, pose, None, None)
            assert result.success
            peak = max(peak, len(adapter._in_flight))
        await adapter.drain()
        # Two poses were in flight at once (no wait for each answer), never more.
        assert peak == MAX_POSES_IN_FLIGHT
        eyes = [c["args"]["eye"][0] for c in calls(log, "ui_camera") if c["args"].get("motion") == "move"]
        assert eyes == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
        await mcp.close()
    asyncio.run(scenario())


def test_an_orbit_without_pivot_is_explained_in_the_log(tmp_path, caplog):
    async def scenario():
        mcp, log = await start_mitcad(tmp_path)
        view = MitCadView(mcp)
        await view.read_state()
        await view.read_view()
        adapter = MitCadAdapter(view)
        client = FakeClient()
        session = AsyncNavigationSession(client, adapter, observation=adapter.observation,
                                         comparison=compare_camera, observer=adapter.on_event)
        session.on_state_change(ConnectionState.CONNECTED)
        session.on_motion_start(9)
        session.on_navigation_query(query(1, 9, ["camera.pose"]))
        await until(lambda: any(getattr(m, "id", None) == 1 for m in client.sent))
        session.on_navigation_state(NavigationState(gesture_id=9, camera=CameraNavigationState(mode="orbit")))
        start = CameraPose.from_value(next(m for m in client.sent if getattr(m, "id", None) == 1)
                                      .result["values"]["camera.pose"])
        for seq in range(1, 4):
            session.on_camera_pose(CameraPose(gesture_id=9, seq=seq, t=(1.0, -200.0, 0.0), r=start.r, fov=start.fov))
        session.on_motion_end(9)
        await until(lambda: not adapter.gesture_active and adapter.report is not None)
        await asyncio.sleep(0.05)
        await session.close()
        await mcp.close()
        assert not [c for c in calls(log, "ui_camera") if c["args"].get("motion")]
    with caplog.at_level("INFO", logger="mitcad_axis_bridge.adapter"):
        asyncio.run(scenario())
    assert any("did not move" in r.message and "no orbit pivot" in r.message for r in caplog.records)


def test_the_free_camera_button_switches_the_mode_hint(tmp_path):
    async def scenario():
        mcp, log = await start_mitcad(tmp_path)
        view = MitCadView(mcp)
        await view.read_state()
        await view.read_view()
        assert "navigation.hint.orbit" in view.tags()
        listener = CommandListener()
        listener.client, listener.mcp = FakeClient(), mcp
        toggled = []

        async def toggle():
            view.free_camera = not view.free_camera
            toggled.append(view.free_camera)
        listener.on_free_camera_toggle = toggle
        assert listener.on_request(Request(id=1, method="command.execute",
                                           params={"name": "mitcad.free_camera.toggle"}))
        await until(lambda: toggled)
        assert toggled == [True] and (1, {"accepted": True}, None) in listener.client.responses
        assert "navigation.hint.free_camera" in view.tags() and "navigation.hint.orbit" not in view.tags()
        assert not calls(log, "ui_command")  # handled by the bridge, not sent to MitCad
        await mcp.close()
    asyncio.run(scenario())


def test_virtual_buttons_run_their_command_once_per_press(tmp_path):
    async def scenario():
        mcp, log = await start_mitcad(tmp_path)
        listener = CommandListener()
        listener.client, listener.mcp = FakeClient(), mcp
        toggled = []

        async def toggle():
            toggled.append(True)
        listener.on_free_camera_toggle = toggle
        listener.on_buttons(0b10)   # virtual button 2 down: fit
        listener.on_buttons(0b10)   # still held: nothing more
        listener.on_buttons(0b11)   # button 1 down too: free camera toggle
        listener.on_buttons(0)      # both up
        listener.on_buttons(0b10)   # button 2 again
        listener.on_buttons(1 << 9)  # button 10: no command
        listener.on_buttons(1 << 4)  # button 5: look at
        await until(lambda: len(calls(log, "ui_command")) == 3 and toggled)
        await asyncio.sleep(0.05)
        assert [c["args"]["id"] for c in calls(log, "ui_command")] == ["view.fit", "view.fit", "view.look_at"]
        assert toggled == [True]
        await mcp.close()
    asyncio.run(scenario())

