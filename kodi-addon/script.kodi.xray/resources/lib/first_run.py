"""Apply device defaults before the service or start page writes any settings."""
import os
from xml.etree import ElementTree

import xbmcaddon
import xbmcvfs

from .engine import ADDON_DATA, internal_usable


def apply_defaults():
    addon = xbmcaddon.Addon()
    if addon.getSetting("frame_source") == "auto":
        # Kodi resolves a previous default="true" to the *new* default in memory.
        # Preserve the previous choice from disk before any setSetting rewrites it.
        path = os.path.join(xbmcvfs.translatePath(ADDON_DATA), "settings.xml")
        try:
            saved = ElementTree.parse(path).find("./setting[@id='frame_source']")
        except (OSError, ElementTree.ParseError):
            saved = None
        if saved is not None and saved.text in ("screen", "file"):
            addon.setSetting("frame_source", saved.text)
            addon = xbmcaddon.Addon()
    if addon.getSetting("engine_mode") != "external" and not internal_usable(addon.getSetting("engine_path")):
        addon.setSetting("engine_mode", "external")
