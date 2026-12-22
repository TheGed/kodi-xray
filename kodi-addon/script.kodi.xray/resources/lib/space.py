"""Free space on this device: X-Ray never fills it.

X-Ray writes three things here: the face engine (about 280 MB, plus the download while it
installs), cast photos for the panel, and the engine's own small database. The engine install
checks the free space first and is refused short of LOW. The photos and the database are
caches: short of LOW their oldest entries are deleted to make room, and saving goes on.
"""
import os
import shutil

import xbmcvfs

LOW = 300 << 20  # below this X-Ray clears its oldest saved data first
ENGINE_UNKNOWN = 450 << 20  # what an engine install takes when GitHub doesn't give the size


def free(path=None):
    """Free bytes where X-Ray keeps its data, or None when the system can't tell."""
    while path and "://" not in path and not os.path.exists(path) and os.path.dirname(path) != path:
        path = os.path.dirname(path)  # not made yet: the disk it will be on (Android: not the profile's)
    for candidate in (path, "special://profile/addon_data/script.kodi.xray/", "special://profile/"):
        if not candidate:
            continue
        try:
            return shutil.disk_usage(xbmcvfs.translatePath(candidate)).free
        except (OSError, ValueError):
            continue
    return None


def low(path=None):
    left = free(path)
    return left is not None and left < LOW


def engine_need(download_size, update=False):
    """Room an engine install needs: the archive, the unpacked engine beside the old one, and
    LOW left over afterwards. The unpacked engine is about twice the archive. An update gives the
    old engine's room back, so a third of LOW is enough meanwhile (an Android TV has little)."""
    return (download_size * 3 if download_size else ENGINE_UNKNOWN) + (LOW // 3 if update else LOW)
