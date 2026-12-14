"""Read one paused MediaCodec Surface through the Android VFS helper."""
import os

import xbmc
import xbmcvfs

from .kodi import CaptureError

REQUEST = "special://temp/kodi-xray-snapshot.request"
SIZE = 1920 * 1080 * 4


def active():
    if not xbmc.getCondVisibility("System.Platform.Android"):
        return False
    decoder = (xbmc.getInfoLabel("Player.Process(videodecoder)") or "").strip().lower()
    return decoder.startswith("amc-") and decoder.endswith("(s)")


def _paused():
    return (xbmc.getCondVisibility("Player.Paused") and xbmc.getCondVisibility("VideoPlayer.IsFullscreen")
            and active())


def capture():
    if not _paused():
        raise CaptureError("Surface is not paused")
    nonce = os.urandom(16).hex()
    try:
        marker = xbmcvfs.File(REQUEST, "w")
        try:
            marker.write(nonce)
        finally:
            marker.close()
        stream = xbmcvfs.File("xraysnapshot://local/" + nonce)
        try:
            image = stream.readBytes(SIZE)
        finally:
            stream.close()
    except (OSError, RuntimeError) as exc:
        raise CaptureError("Surface capture unavailable") from exc
    finally:
        if xbmcvfs.exists(REQUEST):
            xbmcvfs.delete(REQUEST)
    if not image or len(image) != SIZE or not _paused():
        raise CaptureError("Incomplete Surface capture")
    return image, 1920, 1080
