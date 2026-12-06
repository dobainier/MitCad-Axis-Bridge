# SPDX-License-Identifier: 0BSD
"""Entry point of the Windows executable (PyInstaller)."""
import sys

from mitcad_axis_bridge.app import main

if __name__ == "__main__":
    sys.exit(main())
