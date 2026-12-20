"""Engine 30: a paused frame packed without loss for the way to an External engine.

A 1920x1080 frame is 8.3 MB. On a TV's Wi-Fi sending it took 0.7-0.8 s of a 1.5 s press
(Sony, 20 Dec 2026), much longer than finding the faces. As PNG strips made side by side it is
about 1.8 MB, and ready in 0.15 s on the same TV. The engine gets exactly the same pixels;
JPEG would be smaller still, but it moves the face scores."""
import io
import os
from concurrent.futures import ThreadPoolExecutor

STRIPS = 4


def _image():
    """Pillow comes with Kodi (script.module.pil); None where it doesn't load."""
    try:
        from PIL import Image
        return Image
    except Exception:  # noqa: BLE001 - a broken binary module must never cost the press
        return None


def warm():
    """Load Pillow and its PNG writer before the first press needs them: Pillow loads its format
    modules at the first save (about 0.1 s on the Sony)."""
    return pack(bytes(8 * 8 * 4), 8, 8) is not None


def pack(pixels, width, height):
    """The BGRA frame as PNG strips, top to bottom; None when it can't be packed here."""
    image = _image()
    stride = width * 4
    if image is None or width < 1 or height < STRIPS or len(pixels) != stride * height:
        return None
    view = memoryview(pixels)
    step = -(-height // STRIPS)

    def strip(top):
        rows = min(height, top + step) - top
        out = io.BytesIO()
        part = image.frombuffer("RGB", (width, rows), view[top * stride:(top + rows) * stride], "raw", "BGRX", 0, 1)
        part.save(out, "PNG", compress_level=1, compress_type=3)  # zlib's run-length mode: the fastest here
        return out.getvalue()

    try:
        with ThreadPoolExecutor(min(STRIPS, os.cpu_count() or 1)) as pool:
            return list(pool.map(strip, range(0, height, step)))
    except Exception:  # noqa: BLE001 - a Pillow that loads but can't write PNG must never cost the press
        return None
