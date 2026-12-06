# SPDX-License-Identifier: GPL-3.0-only
import math

import pytest
from openaxis.types import CameraPose

from mitcad_axis_bridge import camera as cam


def reply(**camera):
    base = {"eye": [0.0, -200.0, 0.0], "target": [0.0, 0.0, 0.0], "up": [0.0, 0.0, 1.0],
            "height": 100.0, "fov": 30.0, "projection": "perspective", "projection_mode": "perspective"}
    base.update(camera)
    return {"camera": base, "viewport": {"aspect": 2.0, "cursor": [0.5, -0.25], "focused": True}}


def close(a, b, tolerance=1e-9):
    return all(abs(x - y) <= tolerance for x, y in zip(a, b))


def test_snapshot_reads_the_reply():
    view = cam.snapshot_from_reply(reply())
    assert view.distance == pytest.approx(200.0)
    assert view.aspect == 2.0 and view.cursor == (0.5, -0.25) and view.focused is True
    assert view.fov == pytest.approx(math.radians(30.0))


def test_front_view_pose_looks_along_plus_y_with_z_up():
    pose = cam.pose_value(cam.snapshot_from_reply(reply()))
    assert pose["t"] == [0.0, -200.0, 0.0]
    assert pose["fov"] == pytest.approx(math.radians(30.0))
    forward, up = cam.camera_axes(pose["r"])
    assert close((forward.x, forward.y, forward.z), (0, 1, 0))
    assert close((up.x, up.y, up.z), (0, 0, 1))


def test_orthographic_view_reports_its_visible_height():
    view = cam.snapshot_from_reply(reply(projection="orthographic", projection_mode="orthographic"))
    pose = cam.pose_value(view)
    assert "fov" not in pose and pose["ortho_extent"] == 100.0


def test_orthographic_face_is_reported_as_the_perspective_the_stream_will_use():
    view = cam.snapshot_from_reply(reply(projection="orthographic",
                                         projection_mode="perspective_orthographic_faces",
                                         eye=[0.0, -1000.0, 0.0]))
    pose = cam.pose_value(view)
    assert "ortho_extent" not in pose
    expected = 100.0 / (2 * math.tan(math.radians(15.0)))
    assert pose["t"][1] == pytest.approx(-expected)
    # In a 2D sketch MitCad stays orthographic.
    assert cam.pose_value(view, in_2d_sketch=True)["ortho_extent"] == 100.0


def test_round_trip_of_a_tilted_view():
    original = reply(eye=[120.0, -80.0, 90.0], target=[10.0, 5.0, 2.0], up=[0.0, 0.0, 1.0])
    view = cam.snapshot_from_reply(original)
    desired = CameraPose.from_value(cam.pose_value(view))
    args = cam.move_arguments(desired, view)
    assert args["motion"] == "move" and "height" not in args
    assert close(args["eye"], [120.0, -80.0, 90.0], 1e-9)
    assert close(args["target"], [10.0, 5.0, 2.0], 1e-9)
    # The up sent is the camera's: perpendicular to the line of sight, still upward.
    forward = view.forward
    assert abs(sum(u * f for u, f in zip(args["up"], (forward.x, forward.y, forward.z)))) < 1e-9
    assert args["up"][2] > 0.5


def test_target_goes_to_the_pivot_depth():
    view = cam.snapshot_from_reply(reply())
    desired = CameraPose.from_value(cam.pose_value(view))
    args = cam.move_arguments(desired, view, pivot=(30.0, 50.0, -10.0))
    assert close(args["target"], [0.0, 50.0, 0.0])  # 250 mm along +Y from the eye


def test_pivot_behind_the_eye_keeps_the_distance():
    view = cam.snapshot_from_reply(reply())
    desired = CameraPose.from_value(cam.pose_value(view))
    args = cam.move_arguments(desired, view, pivot=(0.0, -500.0, 0.0))
    assert close(args["target"], [0.0, 0.0, 0.0])


def test_orthographic_pose_sends_the_height():
    view = cam.snapshot_from_reply(reply(projection="orthographic", projection_mode="orthographic"))
    desired = CameraPose(t=(5.0, -200.0, 0.0), r=CameraPose.from_value(cam.pose_value(view)).r,
                         ortho_extent=60.0)
    args = cam.move_arguments(desired, view)
    assert args["height"] == 60.0 and close(args["eye"], [5.0, -200.0, 0.0])


def test_locked_rotation_keeps_the_orientation_but_pans():
    view = cam.snapshot_from_reply(reply())
    turned = CameraPose(t=(10.0, -200.0, 0.0), r=(0.0, 0.0, 0.5), fov=view.fov)
    args = cam.move_arguments(turned, view, lock_rotation=True)
    assert close(args["eye"], [10.0, -200.0, 0.0])
    assert close(args["target"], [10.0, 0.0, 0.0]) and close(args["up"], [0.0, 0.0, 1.0])


def test_facts_from_mitcad_shapes():
    assert cam.aabb({"min": [0, 0, 0], "max": [1, 2, 3], "size": [1, 2, 3]}) == {
        "min": [0.0, 0.0, 0.0], "max": [1.0, 2.0, 3.0]}
    assert cam.aabb(None) is None
    hit = {"point": [1, 2, 3], "normal": [0, 0, 1], "bbox": {"min": [0, 0, 0], "max": [4, 4, 4]}}
    assert cam.pick_value(hit) == {"point": [1.0, 2.0, 3.0],
                                   "bounds": {"min": [0.0, 0.0, 0.0], "max": [4.0, 4.0, 4.0]}}
    assert cam.pick_value(None) is None
    plane = {"origin": [0, 0, 5], "normal": [0, 0, 1], "x_axis": [1, 0, 0], "y_axis": [0, 1, 0]}
    assert cam.sketch_plane_value(plane) == {"origin": [0.0, 0.0, 5.0], "normal": [0.0, 0.0, 1.0],
                                             "x_axis": [1.0, 0.0, 0.0]}


def test_translation_scale_follows_the_model_size():
    view = cam.snapshot_from_reply(reply())
    assert cam.translation_scale({"min": [0, 0, 0], "max": [300, 400, 0]}, view) == 125.0
    assert cam.translation_scale(None, view) == 25.0
    assert cam.translation_scale({"min": [0, 0, 0], "max": [1, 1, 1]}, view) == 1.0
