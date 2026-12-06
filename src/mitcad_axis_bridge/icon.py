# SPDX-License-Identifier: GPL-3.0-only
"""The bridge's icon, drawn with Pillow: a ball with an orbit ring.

The ball's colour says the state: grey while waiting for MitCad, amber while
waiting for Rotatrix, green when both are connected.
"""
from __future__ import annotations

from PIL import Image, ImageDraw

GREY = (128, 134, 140)
AMBER = (230, 150, 30)
GREEN = (40, 170, 90)
RING = (40, 110, 200)


def draw(colour=GREEN, size: int = 64) -> Image.Image:
    scale = 4  # draw large, then shrink for smooth edges
    s = size * scale
    image = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(image)
    pad = s * 0.16
    d.ellipse((pad, pad, s - pad, s - pad), fill=colour + (255,))
    shine = s * 0.30
    d.ellipse((shine, shine, shine + s * 0.16, shine + s * 0.16), fill=(255, 255, 255, 110))
    width = max(int(s * 0.07), 1)
    d.ellipse((s * 0.03, s * 0.34, s * 0.97, s * 0.66), outline=RING + (255,), width=width)
    return image.resize((size, size), Image.LANCZOS)


def save_ico(path: str) -> None:
    """The executable's icon, at the sizes Windows uses."""
    draw(GREEN, 256).save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
