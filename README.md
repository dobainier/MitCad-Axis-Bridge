# MitCad axis bridge

Drive [MitCad](https://mitcad.org)'s 3D view with a Rotatrix trackball.
Supports OpenAxis input from Rotatrix.

Hold the Rotatrix navigation key and move the ball: the view orbits about
what is under the pointer (or the selection), pans and zooms, while the
mouse keeps working as usual. The ball orbits in sketches too (Look At turns
the view back onto the sketch); **Lock rotation in sketches** in the icon's
menu keeps to MitCad's lock there instead, so that the ball only pans and zooms.

## Install (Windows)

1. Download **`mitcad-axis-bridge.exe`** from the
   [latest release](https://github.com/dobainier/MitCad-Axis-Bridge/releases/latest).
2. Run it. Windows may first say "Windows protected your PC" because the
   file is not signed: click **More info**, then **Run anyway**.

It installs itself in a few seconds (in your user folder, no administrator
rights needed) and says so in a notification. It then starts with Windows
and keeps an icon near the clock: the ball is grey while MitCad is closed,
amber while waiting for the Rotatrix app, green when both are connected. It
connects to MitCad when MitCad opens and lets Rotatrix go when MitCad closes.
While it waits it does almost nothing: it checks for MitCad every two
seconds.

Right-click the icon for the connections' state, **Open the log** (to report
a problem), **Start with Windows**, **Lock rotation in sketches**,
**Uninstall…** and **Quit**. It is also
in the Start menu.

To update, download the new version and run it: it replaces the installed
one. To uninstall, choose **Uninstall…** in the icon's menu, or uninstall
"MitCad axis bridge" in Windows Settings, Apps. The downloaded file can then
be deleted.

Requirements: Windows 10 or 11, MitCad 0.82 or newer, the Rotatrix app
1.6.0 or newer.

## Rotatrix buttons

Rotatrix bindings reach the bridge as virtual buttons (`openaxis_btn: N` in
the Rotatrix config). The bridge runs:

| Virtual button | Command in MitCad |
| --- | --- |
| 1 | switch orbit / free camera for the next gestures |
| 2 | Fit (the whole shown model) |
| 3 | Home view |
| 4 | Isometric view |
| 5 | Look At (straight at the selected plane, planar face or sketch) |

For example, to make physical button 3 fit the view while MitCad is in
front, add this to the Rotatrix user config
(`%LOCALAPPDATA%\Rotatrix\config.yaml`), then save. Check first in the
Rotatrix editor that your profile does not already use button 3.

```yaml
additions:
  mitcad_buttons:
    description: MitCad axis bridge buttons
    triggers: [ "tag:app.mitcad" ]
    binding_selection: first_active
    bindings:
      - name: Fit
        triggers: [ "btn:3" ]
        openaxis_btn: 2
```

MitCad's own shortcut for Fit is F6, so `send_keys: [tap:f6]` works too.

## Zoom direction

Without the navigation key the ball is a mouse: its twist sends wheel
notches, and MitCad zooms with the wheel in its own direction. To reverse
it, tick **Reverse the zoom direction** in MitCad's Preferences, Navigation
page, Mouse and Trackpad tab (it also reverses the wheel of other mice in
MitCad, not the scrolling of lists).

## How it works

Rotatrix developers: see [docs/INTEGRATING.md](docs/INTEGRATING.md) for
shipping this bridge, or for building MitCad support into the Rotatrix app.

The bridge is a small separate program. It talks to the Rotatrix app through
the [OpenAxis SDK](https://openaxis.rotatrix.com/) and to MitCad through
MitCad's live MCP channel (`mitcad-cli mcp --connect`). Nothing of the SDK
goes into MitCad, which stays MIT-licensed; MitCad exposes vendor-neutral
view tools (MitCad 0.82, [mitcad/Mitcad#934](https://github.com/mitcad/Mitcad/issues/934)).

Rotatrix computes the camera motion and asks for facts; the bridge answers
from MitCad's tools and applies the poses:

| OpenAxis | MitCad |
| --- | --- |
| `world.orientation` | Z up, Front view looking toward +Y, right-handed, mm |
| `camera.pose` | `ui_camera`: eye, target, up; `fov`, or `ortho_extent` = `height` |
| `viewport.aspect`, `viewport.cursor` | `ui_camera` `viewport` |
| `pick.cursor`, `pick.viewport_center` (and `.selection`) | `ui_pick` |
| `model.bounds`, `selection.bounds` | `ui_bounds` |
| `sketch.plane`, tag `viewspace.2d` | `ui_state` (`sketch.plane`, `view_locked`) |
| `document.id` | `ui_state` `document` |
| `navigation.translation_scale` | a quarter of the shown model's diagonal |
| Poses during a gesture | `ui_camera` with `motion: "move"`, at most two in flight; `motion: "end"` when the gesture ends |
| Mouse moves during a gesture | resource `mitcad://camera` (changes MitCad did not get from the bridge) |
| Device buttons | `ui_command`, view commands only: nothing from the trackball can change the design |

Details:

- The target sent to MitCad lies on the line of sight at the pivot's depth,
  so MitCad's own orbit and the visible height stay consistent.
- With Perspective with Orthographic Faces, MitCad stays in perspective
  while a pose stream runs, so the bridge reports the view as perspective
  from the start of a gesture.
- Where rotation is locked outside a 2D sketch, the bridge keeps the
  orientation and applies only the pan and the zoom.
- Each gesture logs one line: the poses sent and MitCad's answer time, or
  why the camera did not move.
- MitCad lists the bridge among its incoming connections as
  `mitcad-axis-bridge`; it takes one of MitCad's 8 connection slots. The
  bridge needs MitCad's live channel (not started with `--no-mcp`).

Known limits: the orbit pivot is not drawn (MitCad has no tool for an
external marker yet); a change of field of view during a gesture is
ignored; the camera mode chosen with virtual button 1 is not kept across
restarts.

## From source

With Python 3.11 or newer:

```sh
python -m pip install --pre ".[app]"
mitcad-axis-bridge-tray      # the tray application
mitcad-axis-bridge --help    # the command-line bridge, with a console log
```

Tests (no device needed; they run against a fake MitCad and drive the SDK's
real navigation session):

```sh
python -m pip install --pre ".[test]"
python -m pytest
```

The Windows executable is built by GitHub Actions
(`.github/workflows/build.yml`) for every change. A release is published when
`main` gets a new version number (`src/mitcad_axis_bridge/__init__.py`), or
for a pushed `v*` tag.

## Licence

The bridge's own code is under the Zero-Clause BSD licence (0BSD,
[LICENSE](LICENSE)): anyone may use, copy, change and distribute it, for any
purpose, in open or closed software, without conditions or credit.

The executable also bundles the OpenAxis SDK (offered under the Elastic
License 2.0 or GPLv3, used here under GPLv3), Python and other open-source
packages, each under its own licence; their texts are in
`THIRD_PARTY_LICENSES.txt` with each release. Because of the SDK, the
executable as a whole is distributed under the GPLv3's terms; its source is
this repository and the SDK's. OpenAxis and Rotatrix are names of Icebound
Flame LLC; MitCad is MitCad's. This bridge is an independent project, not
made or endorsed by either.

## Changes

- **0.8.0**: the ball orbits in sketches by default; **Lock rotation in
  sketches** in the icon's menu (or `--lock-sketch-rotation`) keeps to
  MitCad's lock there.
- **0.7.0**: virtual button 5 runs Look At; `view.look_at` is accepted as a
  named command too.
- **0.6.1**: the bridge's own code is now under 0BSD (was GPL-3.0-only).
- **0.6.0**: installs itself (Start menu, Windows' installed apps, start with
  Windows) and announces it; Uninstall… in the icon's menu; updates by
  running a newer download; the icon always shows; `--portable` mode.
- **0.5.1**: the full licence texts of the bundled software in
  `THIRD_PARTY_LICENSES.txt`.
- **0.5.0**: Windows executable with a tray icon; starts with Windows, shows
  and connects while MitCad runs; no Python needed.
- **0.3.0**: device buttons through Rotatrix virtual buttons (`openaxis_btn`).
- **0.2.0**: poses pipelined (up to two in flight); orbit/free camera toggle;
  one log line per gesture.
- **0.1.0**: first version.
