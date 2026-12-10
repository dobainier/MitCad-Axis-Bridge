# Integrating MitCad in Rotatrix: notes for the Rotatrix developers

This repository is a working MitCad integration for Rotatrix, used daily on
Windows with a Rotatrix trackball, Rotatrix 1.6 and MitCad 0.82. This page is
for the Rotatrix developers: how to ship it as it is, how to build the same
integration into the Rotatrix app, and what we learned on the way.

## 1. Ship this bridge as it is

The bridge is what you suggested to MitCad users: a separate process that
runs the OpenAxis Python SDK (under GPLv3) and drives MitCad through MitCad's
own control channel. MitCad (MIT) contains nothing of the SDK.

For the integration catalog:

| Item | Value |
| --- | --- |
| Download | `mitcad-axis-bridge.exe` from the [latest release](https://github.com/dobainier/MitCad-Axis-Bridge/releases/latest) (Windows x64, about 18 MB, unsigned) |
| Build | GitHub Actions, `.github/workflows/build.yml` (PyInstaller, Python 3.13) |
| Run, self-installing | `mitcad-axis-bridge.exe`: installs into `%LOCALAPPDATA%\Programs\MitCad axis bridge`, adds a Start menu shortcut, an entry in Windows' installed apps and a start with Windows, then runs from there |
| Run, managed by a launcher | `mitcad-axis-bridge.exe --portable`: runs where it is, installs nothing |
| Uninstall | `"<installed exe>" --uninstall`, or Windows' installed apps |
| One instance | named mutex `Local\MitCadAxisBridge`; a named event `Local\MitCadAxisBridgeQuit` asks the running one to quit |
| Application identity | OpenAxis `target.app` = `mitcad`, `target.pid` = MitCad's process; tags `app.mitcad`, `workspace.modeling` or `workspace.sketch`, `viewspace.2d`, `navigation.hint.orbit` or `navigation.hint.free_camera` |
| Capabilities | `navigation`, `commands` |
| Lifetime | waits for `mitcad.exe` (a process snapshot every 2 s), connects to MitCad when it runs, connects to Rotatrix while MitCad is connected |
| Log | `%LOCALAPPDATA%\MitCad axis bridge\bridge.log`, one line per gesture with MitCad's answer time |

Device buttons reach the bridge as virtual buttons (`openaxis_btn`), since a
Rotatrix binding cannot send a named command: 1 switches orbit and free
camera (through the hint tags), 2 is Fit, 3 Home, 4 Isometric, 5 Look At.
Named `command.execute` requests (`view.fit`, `view.home`, `view.front` …
`view.iso`, `view.look_at`, `view.orthographic`, `view.perspective`) work
too, through an allowlist.

## 2. Build MitCad support into the Rotatrix app

Nothing in this integration needs Python. The Rotatrix app could talk to
MitCad directly, as this bridge does, and offer MitCad without any extra
program. Everything MitCad exposes is documented in MitCad's
[`docs/mcp.md`](https://github.com/mitcad/Mitcad/blob/main/docs/mcp.md)
("Live MCP" and "Scene-aware navigation", MitCad 0.82 and newer).

### Connecting

- `mitcad-cli mcp --list-instances` prints the live MitCad windows as JSON
  (`instance`, `pid`, …). `mitcad-cli` is in MitCad's installation folder
  (`C:\Program Files\Mitcad\bin` or `%LOCALAPPDATA%\Programs\Mitcad\bin` on
  Windows).
- `mitcad-cli mcp --connect --instance <id>` is a stdio bridge to that window:
  newline-delimited JSON-RPC 2.0 (MCP). It authenticates with the user's
  token, so the Rotatrix app needs no secret of its own. Start it without a
  console window (`CREATE_NO_WINDOW`).
- Handshake: `initialize` with a `clientInfo` name, then
  `notifications/initialized`. Tools are called with `tools/call`; their
  results are in `structuredContent`.
- MitCad must run with its live channel (not `--no-mcp`); the connection
  takes one of MitCad's 8 client slots and shows in MitCad's Incoming
  connections menu.

### Facts for a navigation query

| OpenAxis | MitCad |
| --- | --- |
| `world.orientation` | constant: up `[0,0,1]`, forward `[0,1,0]` (the Front view looks from -Y), right-handed; units mm |
| `camera.pose` | `ui_camera` (no arguments): `eye`, `target`, `up`; `fov` in degrees; `height` = visible height at the target in mm = `ortho_extent` |
| `viewport.aspect`, `viewport.cursor` | `ui_camera` → `viewport.aspect`, `viewport.cursor` (normalized, null outside the view) |
| focus | `ui_camera` → `viewport.focused` |
| `pick.cursor`, `pick.viewport_center` | `ui_pick` `{"at": ["cursor"]}` or `["center"]` → `picks[0]`: `point`, `normal`, `bbox` |
| `.selection` picks | `ui_pick` with `"selection": true` (unselected bodies do not hide) |
| `model.bounds`, `selection.bounds` | `ui_bounds` `{"of": "shown"}` or `"selection"` → `bounds.min`, `bounds.max` (world, mm) |
| `sketch.plane` | `ui_state` → `sketch.plane` (`origin`, `normal`, `x_axis`, `y_axis`) |
| `viewspace.2d` | `ui_state.mode == "sketch"`, `ui_state.view_locked == "rotation"` and an orthographic projection |
| `document.id` | `ui_state` → `document` |

### Applying poses

- During a gesture: `ui_camera` with `{"motion": "move", "eye", "target", "up"}`
  (plus `height` in orthographic). MitCad applies the latest pose at its next
  drawn frame and drops older ones, so a client need not wait for each
  answer: this bridge keeps at most two poses in flight.
- After the gesture: `ui_camera {"motion": "end"}` once. MitCad then settles
  the view (Perspective with Orthographic Faces may go back to orthographic,
  the grid is rebuilt). Send it after the last move has been answered.
- MitCad takes only `eye`, `target`, `up` and `height` in a stream: a field of
  view or projection change ends the stream, so ignore `fov` changes during a
  gesture.
- Put the target on the line of sight at the pivot's depth (else at the
  current distance): MitCad's own orbit and its visible height then stay
  consistent after the gesture.
- MitCad does not enforce `view_locked`: where rotation is locked outside a
  2D sketch, keep the orientation and apply only the pan and the zoom.
- In a sketch MitCad reports the rotation locked until its Lock Rotation
  frees it for that sketch. The bridge orbits there anyway by default (its
  users asked for it; MitCad's Look At turns back onto the sketch) and keeps
  to the lock only with its *Lock rotation in sketches* option.

### Following changes made in MitCad

`resources/subscribe` to `mitcad://camera` gives at most one
`notifications/resources/updated` per drawn frame. Reading the resource gives
the camera, a `cause` (`mouse`, `command`, `projection`, `resize`, `mcp`) and
`own: true` when this connection moved it. During a gesture, a change that is
not `own` is a native change: send it to the navigation session (this bridge
returns it from the session's observation callback, which the SDK turns into
a `camera.delta` or a rebase). Outside gestures, ignore the notifications.

### Context

Bind a gesture to `ui_state`'s `document`, `mode` and `sketch.uid`; when one
changes (another design, a sketch entered or left), cancel the gesture. This
bridge reads `ui_state` four times a second, once a second during a gesture.

### Measured

On the maintainer's Windows PC with a medium design, the Rotatrix app sends a
pose every 16.6 ms; MitCad answered each `motion: "move"` in about 25 ms on
average (49 ms at most). Waiting for each answer, the view followed the ball
about 33 ms behind (60 ms at most) and a third of the poses were replaced by
newer ones; with two poses in flight the view follows at MitCad's frame rate.

### What MitCad does not offer yet

- No tool draws an external pivot marker: the orbit pivot is not shown.
- No pose stream for objects: `object.pose` is not mapped.

## 3. Reusing the code

The code in this repository is under the Zero-Clause BSD licence (0BSD):
take any part of it into the Rotatrix app or anywhere else, under any
licence, without asking and without credit. (The released executable
bundles your SDK under its GPLv3 option; that concerns the executable only,
not this code.)

Where to look:

| File | Content |
| --- | --- |
| `src/mitcad_axis_bridge/camera.py` | Pure conversions: MitCad camera ↔ OpenAxis pose, target at the pivot depth, rotation lock, picks, bounds |
| `src/mitcad_axis_bridge/adapter.py` | The SDK's `AsyncNavigationSession` adapter: context, lazy facts, pose streaming, motion end, native changes, gesture log |
| `src/mitcad_axis_bridge/mcp.py` | A small MCP client over `mitcad-cli mcp --connect` |
| `src/mitcad_axis_bridge/bridge.py` | Lifetime: MitCad detection, both connections, reconnection, state polling, tags |
| `src/mitcad_axis_bridge/commands.py` | Virtual buttons and `command.execute` → MitCad view commands |
| `src/mitcad_axis_bridge/app.py`, `desktop.py` | Windows tray application, installation |
| `tests/fake_mitcad.py` | A fake MitCad with the 0.82 tools, for tests without MitCad or a device |
