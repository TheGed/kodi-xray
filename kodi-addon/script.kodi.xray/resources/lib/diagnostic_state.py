"""Small local records shared by the Kodi service and its read-only dialogs."""
import hashlib
import json
import os
import tempfile

import xbmcvfs

from .engine import ADDON_DATA


def _path(name):
    return os.path.join(xbmcvfs.translatePath(ADDON_DATA), name)


def read_state(name):
    try:
        with open(_path(name), encoding="utf-8") as handle:
            record = json.load(handle)
        return record if isinstance(record, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(name, record):
    target = _path(name)
    folder = os.path.dirname(target)
    temporary = None
    try:
        os.makedirs(folder, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as handle:
            temporary = handle.name
            json.dump(record, handle, separators=(",", ":"))
        os.replace(temporary, target)
        temporary = None
    except OSError:
        pass
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def server_key(url):
    # The address may contain credentials. Only a key for lookup belongs in records.
    return hashlib.sha256(url.strip().rstrip("/").encode("utf-8")).hexdigest()
