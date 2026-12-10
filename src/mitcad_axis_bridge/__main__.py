# SPDX-License-Identifier: 0BSD
"""Command line: ``mitcad-axis-bridge`` or ``python -m mitcad_axis_bridge``."""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from . import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mitcad-axis-bridge",
        description="Drive MitCad's 3D view with a Rotatrix trackball (OpenAxis).")
    parser.add_argument("--cli", help="path of mitcad-cli (default: found automatically)")
    parser.add_argument("--instance", help="the MitCad instance to drive (see mitcad-cli mcp --list-instances)")
    parser.add_argument("--url", default="ws://127.0.0.1:6607", help="the Rotatrix app's OpenAxis endpoint")
    parser.add_argument("--lock-roll", action=argparse.BooleanOptionalAction, default=None,
                        help="ask Rotatrix to keep the view upright (default: Rotatrix's profile decides)")
    parser.add_argument("--lock-sketch-rotation", action="store_true",
                        help="keep to MitCad's rotation lock in sketches: pan and zoom only there "
                             "(default: the ball orbits in sketches too)")
    parser.add_argument("--log-level", default="info", choices=("debug", "info", "warning"))
    parser.add_argument("--log-file", help="also write the log to this file")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if args.log_file:
        handlers.append(logging.FileHandler(args.log_file, encoding="utf-8"))
    logging.basicConfig(level=getattr(logging, args.log_level.upper()), handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    try:
        from .bridge import Options, run
    except ImportError as error:
        print(f"The OpenAxis SDK is missing ({error}). Install it with:\n"
              "  python -m pip install --pre openaxis", file=sys.stderr)
        return 2

    options = Options(cli=args.cli, instance=args.instance, url=args.url, lock_roll=args.lock_roll,
                      lock_sketch_rotation=(lambda: True) if args.lock_sketch_rotation else None)
    try:
        asyncio.run(run(options))
    except KeyboardInterrupt:
        pass
    except FileNotFoundError as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
