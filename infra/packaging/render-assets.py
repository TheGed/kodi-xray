#!/usr/bin/env python3
"""Render the add-on icon, solid textures and match labels for Kodi."""

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[2] / "kodi-addon" / "script.kodi.xray" / "resources"


def icon() -> None:
    image = Image.new("RGB", (512, 512), "#151515")
    draw = ImageDraw.Draw(image)
    accent = "#db0a5b"
    white = "#f0f0f0"
    for start, end in (
        ((86, 160), (166, 160)),
        ((346, 160), (426, 160)),
        ((86, 352), (166, 352)),
        ((346, 352), (426, 352)),
    ):
        draw.line((start, end), fill=accent, width=18)
        for point in (start, end):
            draw.ellipse((point[0] - 9, point[1] - 9, point[0] + 9, point[1] + 9), fill=accent)
    draw.ellipse((164, 164, 348, 348), outline=white, width=18)
    draw.ellipse((210, 228, 234, 252), fill=white)
    draw.ellipse((278, 228, 302, 252), fill=white)
    points = []
    for step in range(41):
        t = step / 40
        inverse = 1 - t
        x = inverse**3 * 218 + 3 * inverse**2 * t * 243 + 3 * inverse * t**2 * 269 + t**3 * 294
        y = inverse**3 * 294 + 3 * inverse**2 * t * 312 + 3 * inverse * t**2 * 312 + t**3 * 294
        points.append((round(x), round(y)))
    draw.line(points, fill=white, width=12, joint="curve")
    for point in (points[0], points[-1]):
        draw.ellipse((point[0] - 6, point[1] - 6, point[0] + 6, point[1] + 6), fill=white)
    image.save(ROOT / "icon.png", optimize=True)


def texture(name: str, color: str) -> None:
    Image.new("RGB", (8, 8), color).save(ROOT / "media" / name, optimize=True)


def sweep() -> None:
    """One soft alpha mask, scaled and tinted over the pending face in Kodi."""
    image = Image.new("RGBA", (64, 8), "white")
    mask = Image.new("L", image.size)
    mask.putdata([round(255 * (1 - ((2 * x / 63) - 1) ** 2) ** 3) for x in range(64)] * 8)
    image.putalpha(mask)
    image.save(ROOT / "media" / "sweep.png", optimize=True)


def match_labels(font_path: Path) -> None:
    """Compile fixed 16 px labels into double-resolution masks tinted by Kodi.

    Use Estuary's NotoSans-Regular.ttf. Render large to avoid small-size hinting
    differences. Keep the logical widths in sync with OverlayWindow.MATCH_WIDTHS.
    """
    font = ImageFont.truetype(str(font_path), 16 * 16)
    for text, width in (("Small region", 96), ("Low similarity", 106), ("Close candidates", 128), ("Possible", 64)):
        mask = Image.new("L", (width * 16, 18 * 16))
        draw = ImageDraw.Draw(mask)
        left, top, right, bottom = font.getbbox(text)
        x = (mask.width - right - left) // 2
        y = (mask.height - bottom - top) // 2
        if x + left < 0 or y + top < 0:
            raise ValueError(f"{text} does not fit with this font")
        draw.text((x, y), text, fill=255, font=font)
        size = (width * 2, 36)
        texture = Image.new("RGBA", size, "white")
        texture.putalpha(mask.resize(size, Image.Resampling.LANCZOS))
        name = "match-" + text.lower().replace(" ", "-") + ".png"
        texture.save(ROOT / "media" / name, optimize=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sweep", action="store_true", help="Only rebuild the pending face mask")
    parser.add_argument("--match-labels", type=Path, metavar="NotoSans-Regular.ttf",
                        help="Only rebuild the four match label masks")
    args = parser.parse_args()
    if args.sweep:
        sweep()
    elif args.match_labels:
        match_labels(args.match_labels)
    else:
        icon()
        sweep()
        texture("dark.png", "#151515")
        texture("accent.png", "#db0a5b")
