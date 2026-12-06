# SPDX-License-Identifier: GPL-3.0-only
"""Conversions between MitCad's live camera and OpenAxis navigation values.

Pure functions only: no I/O, no SDK transport. MitCad's MCP channel reports
an eye/target/up camera in mm, a vertical field of view in degrees and the
visible height at the target in mm. OpenAxis uses a position plus a
rotation vector, with exactly one projection: ``fov`` (radians) or
``ortho_extent`` (full visible height in scene units).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from openaxis.geometry import Quat, Vec3, pose_from_look_at

# MitCad's world: Z up, right-handed; the Front view looks from -Y toward +Y.
WORLD_ORIENTATION = {"forward": [0.0, 1.0, 0.0], "up": [0.0, 0.0, 1.0], "handedness": "right"}

_MIN_DISTANCE = 1e-3  # mm


def _vec(values) -> Vec3:
    x, y, z = (float(v) for v in values)
    return Vec3(x, y, z)


def _list(v: Vec3) -> list[float]:
    return [v.x, v.y, v.z]


@dataclass(frozen=True)
class ViewSnapshot:
    """What one MitCad camera read says, normalized for navigation."""

    eye: Vec3
    target: Vec3
    up: Vec3
    height: float           # mm visible at the target, top to bottom
    fov: float              # radians, the perspective field of view in force
    projection: str         # "orthographic" or "perspective" (in use now)
    projection_mode: str    # "orthographic", "perspective" or "perspective_orthographic_faces"
    aspect: float | None
    cursor: tuple[float, float] | None
    focused: bool | None

    @property
    def distance(self) -> float:
        return max((self.eye - self.target).length(), _MIN_DISTANCE)

    @property
    def forward(self) -> Vec3:
        return (self.target - self.eye).normalized()


def snapshot_from_reply(reply: dict) -> ViewSnapshot:
    """Build a snapshot from a ``ui_camera`` reply (or the camera resource)."""
    camera = reply.get("camera", reply)
    viewport = reply.get("viewport") or {}
    fov_deg = camera.get("fov")
    fov = math.radians(float(fov_deg)) if fov_deg else math.radians(30.0)
    aspect = viewport.get("aspect")
    if aspect is None:
        size = viewport.get("view_size") or camera.get("view_size")
        if size and len(size) == 2 and size[1]:
            aspect = float(size[0]) / float(size[1])
    cursor = viewport.get("cursor")
    return ViewSnapshot(
        eye=_vec(camera["eye"]),
        target=_vec(camera["target"]),
        up=_vec(camera["up"]),
        height=float(camera["height"]),
        fov=fov,
        projection=str(camera.get("projection", "perspective")),
        projection_mode=str(camera.get("projection_mode", camera.get("projection", "perspective"))),
        aspect=float(aspect) if aspect else None,
        cursor=(float(cursor[0]), float(cursor[1])) if cursor else None,
        focused=viewport.get("focused"),
    )


def streams_in_perspective(view: ViewSnapshot, in_2d_sketch: bool) -> bool:
    """Whether a pose stream will show this view in perspective.

    MitCad keeps Perspective with Orthographic Faces in perspective while a
    stream runs (outside a 2D sketch), even if the view shows a face in
    orthographic at the start. Report the projection the gesture will use.
    """
    if view.projection == "perspective":
        return True
    return view.projection_mode == "perspective_orthographic_faces" and not in_2d_sketch


def pose_value(view: ViewSnapshot, in_2d_sketch: bool = False) -> dict:
    """OpenAxis ``camera.pose`` value for a MitCad view."""
    eye = view.eye
    if streams_in_perspective(view, in_2d_sketch):
        if view.projection != "perspective":
            # Shown orthographic along a face, streamed in perspective: the
            # perspective eye that shows the same height at the target.
            distance = view.height / (2.0 * math.tan(view.fov / 2.0))
            eye = view.target - view.forward * distance
        pose = pose_from_look_at(eye, view.target, view.up, fov=view.fov)
        return {"t": list(pose.t), "r": list(pose.r), "fov": pose.fov}
    pose = pose_from_look_at(eye, view.target, view.up, ortho_extent=view.height)
    return {"t": list(pose.t), "r": list(pose.r), "ortho_extent": pose.ortho_extent}


def camera_axes(r) -> tuple[Vec3, Vec3]:
    """(forward, up) of an OpenAxis rotation vector."""
    q = Quat.from_rotvec(*(float(v) for v in r))
    up = q.rotate(Vec3(0, 1, 0))
    backward = q.rotate(Vec3(0, 0, 1))
    return Vec3(-backward.x, -backward.y, -backward.z), up


def move_arguments(desired, reference: ViewSnapshot, pivot=None, lock_rotation: bool = False) -> dict:
    """``ui_camera`` arguments (``motion: move``) for an OpenAxis pose.

    ``desired`` has ``t``, ``r`` and one projection. The target is placed on
    the line of sight at the pivot's depth (orbit), else at the reference
    view's distance, so MitCad's own orbit centre and its height at the
    target stay meaningful. With ``lock_rotation`` the reference
    orientation is kept and only the pan and the zoom are applied.
    """
    eye = _vec(desired.t)
    if lock_rotation:
        forward, up = reference.forward, reference.up
    else:
        forward, up = camera_axes(desired.r)
    distance = reference.distance
    if pivot is not None:
        depth = (_vec(pivot) - eye).dot(forward)
        if depth > _MIN_DISTANCE:
            distance = depth
    target = eye + forward * distance
    args = {"motion": "move", "eye": _list(eye), "target": _list(target), "up": _list(up)}
    ortho = getattr(desired, "ortho_extent", None)
    if ortho is not None:
        args["height"] = float(ortho)
    return args


def aabb(box) -> dict | None:
    """OpenAxis AABB from MitCad's ``{min, max, ...}`` box."""
    if not box or box.get("min") is None or box.get("max") is None:
        return None
    return {"min": [float(v) for v in box["min"]], "max": [float(v) for v in box["max"]]}


def pick_value(hit) -> dict | None:
    """OpenAxis pick result from one ``ui_pick`` hit (or None for a miss)."""
    if not hit or hit.get("point") is None:
        return None
    value = {"point": [float(v) for v in hit["point"]]}
    bounds = aabb(hit.get("bbox"))
    if bounds is not None:
        value["bounds"] = bounds
    return value


def sketch_plane_value(plane) -> dict | None:
    if not plane or plane.get("origin") is None or plane.get("normal") is None:
        return None
    value = {"origin": [float(v) for v in plane["origin"]],
             "normal": [float(v) for v in plane["normal"]]}
    if plane.get("x_axis") is not None:
        value["x_axis"] = [float(v) for v in plane["x_axis"]]
    return value


def translation_scale(model_bounds: dict | None, view: ViewSnapshot) -> float:
    """World distance per quarter ball turn in free camera (Rotatrix's unit).

    A quarter of the model's diagonal, else a quarter of the visible height,
    so travel feels the same for a 10 mm part and a 2 m frame.
    """
    if model_bounds:
        lo, hi = model_bounds["min"], model_bounds["max"]
        diagonal = math.dist(lo, hi)
        if diagonal > 0:
            return max(diagonal / 4.0, 1.0)
    return max(view.height / 4.0, 1.0)
