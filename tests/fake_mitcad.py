# SPDX-License-Identifier: GPL-3.0-only
"""A stand-in for ``mitcad-cli mcp --connect``: MitCad 0.82's live tools, in memory.

Speaks newline-delimited JSON-RPC on stdio. Every tool call is appended as one
JSON line to the log file given as the first argument, for the tests to read.
The tool ``test_native_move`` moves the camera as the user's mouse would.
"""
from __future__ import annotations

import json
import sys
import time

LOG = open(sys.argv[1], "a", encoding="utf-8") if len(sys.argv) > 1 else None

camera = {"eye": [0.0, -200.0, 0.0], "target": [0.0, 0.0, 0.0], "up": [0.0, 0.0, 1.0],
          "height": 100.0, "fov": 30.0, "projection": "perspective",
          "projection_mode": "perspective", "view_size": [1600, 900]}
viewport = {"aspect": 1600 / 900, "view_size": [1600, 900], "cursor": [0.25, -0.5], "focused": True}
state = {"document": "D1", "mode": "idle", "sketch": None, "view_locked": None,
         "selection": [{"body": "Body1"}]}
revision = 0
cause, own = "mouse", False
subscribed = set()
stream = {"pose": 0, "active": False}
delay = {"move": 0.0}


def send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def compact():
    return {k: camera[k] for k in ("eye", "target", "up", "height", "projection")}


def camera_changed(new_cause, by_us):
    global revision, cause, own
    revision += 1
    cause, own = new_cause, by_us
    if "mitcad://camera" in subscribed:
        send({"jsonrpc": "2.0", "method": "notifications/resources/updated",
              "params": {"uri": "mitcad://camera"}})


def tool(name, args):
    if name == "ui_state":
        return dict(state)
    if name == "ui_camera":
        motion = args.get("motion")
        if motion == "move":
            time.sleep(delay["move"])
            stream["active"] = True
            stream["pose"] += 1
            for key in ("eye", "target", "up", "height"):
                if key in args:
                    camera[key] = args[key]
            camera_changed("mcp", True)
            return {"motion": "move", "pose": stream["pose"], "applied_pose": stream["pose"],
                    "coalesced": 0, "revision": revision, "camera": compact()}
        if motion == "end":
            streamed = stream["active"]
            stream["active"] = False
            return {"motion": "end", "streamed": streamed, "camera": dict(camera),
                    "viewport": dict(viewport)}
        changed = any(key in args for key in ("eye", "target", "up", "height", "fov", "projection"))
        for key in ("eye", "target", "up", "height", "fov", "projection"):
            if key in args:
                camera[key] = args[key]
        if changed:
            camera_changed("mcp", True)
        return {"camera": dict(camera), "framed": "none", "changed": changed,
                "revision": revision, "viewport": dict(viewport)}
    if name == "ui_pick":
        hits = []
        for where in args.get("at", ["cursor"]):
            if args.get("selection") and not state["selection"]:
                hits.append(None)
            else:
                hits.append({"point": [10.0, 5.0, 2.0], "normal": [0, -1, 0], "uid": "B1",
                             "occurrence": [], "distance": 190.0,
                             "bbox": {"min": [0, 0, 0], "max": [20, 10, 4],
                                      "size": [20, 10, 4], "center": [10, 5, 2]}})
        return {"document": "D1", "at": args.get("at"), "picks": hits}
    if name == "ui_bounds":
        if args.get("of") == "selection" and not state["selection"]:
            return {"document": "D1", "of": "selection", "bounds": None, "count": 0}
        return {"document": "D1", "of": args.get("of", "shown"), "count": 1,
                "bounds": {"min": [-30, -40, 0], "max": [30, 40, 120],
                           "size": [60, 80, 120], "center": [0, 0, 60]}}
    if name == "ui_command":
        if args.get("id") == "view.fit":
            camera["height"] = 150.0
            camera_changed("command", False)
        return {"document": "D1", "command": args.get("id"), "camera": dict(camera)}
    if name == "test_native_move":
        camera["eye"] = [50.0, -190.0, 20.0]
        camera_changed("mouse", False)
        return {"camera": dict(camera)}
    if name == "test_set_move_delay":
        delay["move"] = float(args.get("seconds", 0.0))
        return {}
    if name == "test_set_state":
        state.update(args)
        return dict(state)
    raise KeyError(name)


def handle(message):
    method, request_id = message.get("method"), message.get("id")
    params = message.get("params") or {}
    if request_id is None:
        return
    if method == "initialize":
        result = {"protocolVersion": "2025-11-25", "serverInfo": {"name": "mitcad", "version": "0.82.0"},
                  "capabilities": {"tools": {}, "resources": {"subscribe": True}}}
    elif method == "resources/subscribe":
        subscribed.add(params["uri"])
        result = {}
    elif method == "resources/read":
        body = {"camera": dict(camera), "revision": revision, "cause": cause, "own": own,
                "client": "mitcad-axis-bridge" if own else None, "motion": stream["active"],
                "document": "D1"}
        result = {"contents": [{"uri": params["uri"], "mimeType": "application/json",
                                "text": json.dumps(body)}]}
    elif method == "tools/call":
        name, args = params["name"], params.get("arguments") or {}
        if LOG:
            LOG.write(json.dumps({"tool": name, "args": args}) + "\n")
            LOG.flush()
        try:
            content = tool(name, args)
            result = {"content": [{"type": "text", "text": json.dumps(content)}],
                      "structuredContent": content}
        except KeyError:
            content = {"error": f"unknown tool {name}"}
            result = {"content": [{"type": "text", "text": json.dumps(content)}],
                      "structuredContent": content, "isError": True}
    else:
        send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not found"}})
        return
    send({"jsonrpc": "2.0", "id": request_id, "result": result})


for line in sys.stdin:
    line = line.strip()
    if line:
        handle(json.loads(line))
