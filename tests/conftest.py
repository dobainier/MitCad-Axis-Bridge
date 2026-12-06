# SPDX-License-Identifier: GPL-3.0-only
"""Test setup: find the OpenAxis SDK, stub its transport when it is not installed.

The tests never open a WebSocket: they drive the SDK's navigation session
directly. When msgpack, websockets or ecdsa are missing (a checkout of the SDK
without its dependencies), empty stand-ins let ``openaxis.client`` import.
Set OPENAXIS_SDK to the SDK's ``py/openaxis/src`` folder to test a checkout.
"""
from __future__ import annotations

import os
import sys
import types
from pathlib import Path

sdk = os.environ.get("OPENAXIS_SDK")
if sdk:
    sys.path.insert(0, str(Path(sdk)))


def _stub(name: str, **attributes) -> None:
    try:
        __import__(name)
    except ImportError:
        module = types.ModuleType(name)
        for key, value in attributes.items():
            setattr(module, key, value)
        sys.modules[name] = module


_stub("msgpack", packb=lambda *a, **k: b"", unpackb=lambda *a, **k: {})
_stub("websockets", connect=None)
if "websockets.asyncio" not in sys.modules:
    try:
        import websockets.asyncio.client  # noqa: F401
    except ImportError:
        sys.modules["websockets.asyncio"] = types.ModuleType("websockets.asyncio")
        sys.modules["websockets.asyncio.client"] = types.ModuleType("websockets.asyncio.client")
        sys.modules["websockets.asyncio.client"].ClientConnection = object
_stub("ecdsa", NIST256p=None, VerifyingKey=None)

FAKE_MITCAD = Path(__file__).with_name("fake_mitcad.py")
