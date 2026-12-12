"""Check for Updates (owner, 2026-12-12: "Kodi should do the installing").

X-Ray reads the newest version in its Kodi repository. When there is a newer one it asks
Kodi to refresh its repositories right away (instead of at Kodi's daily check), so Kodi's
own installer installs it: Kodi stops the add-on, replaces the files and keeps its records.
X-Ray never replaces its own files.
"""
import re
import urllib.request
import xml.etree.ElementTree as ElementTree

import xbmc
import xbmcaddon
import xbmcgui

from .kodi import json_rpc

ADDON_ID = "script.kodi.xray"
REPO_ID = "repository.kodi-xray"
ADDONS_XML = "https://theged.github.io/kodi-xray/addons.xml"
AUTO_INSTALL = 0  # Kodi's general.addonupdates: 0 install automatically, 1 notify, 2 never


def version_key(text):
    return tuple(int(part) for part in re.findall(r"\d+", text or ""))


def latest_version(timeout=10):
    """The X-Ray version the repository offers, or None when it lists none."""
    request = urllib.request.Request(ADDONS_XML, headers={"User-Agent": "kodi-xray"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        root = ElementTree.fromstring(response.read())
    for addon in root.iter("addon"):
        if addon.get("id") == ADDON_ID:
            return addon.get("version")
    return None


def check(installed):
    """("newer" | "current" | "offline", latest version or None)."""
    try:
        latest = latest_version()
    except Exception:
        return "offline", None
    if latest and version_key(latest) > version_key(installed):
        return "newer", latest
    return "current", latest


def run():
    """Ask, say what happens, and return True when Kodi was asked to install an update
    (the menu then closes, so no X-Ray dialog is open while Kodi replaces the add-on)."""
    installed = xbmcaddon.Addon().getAddonInfo("version")
    dialog = xbmcgui.Dialog()
    state, latest = check(installed)
    if state == "offline":
        dialog.ok("Kodi X-Ray", "Can’t reach the update server. Check the internet connection and try again.")
        return False
    if state == "current":
        dialog.ok("Kodi X-Ray", "Kodi X-Ray is up to date ({}).".format(installed))
        return False
    have = "Kodi X-Ray {} is available (you have {}).".format(latest, installed)
    if not xbmc.getCondVisibility("System.HasAddon({})".format(REPO_ID)):
        dialog.ok("Kodi X-Ray", have + " Install the Kodi X-Ray Repository so Kodi can update it "
                                       "(github.com/TheGed/kodi-xray).")
        return False
    xbmc.executebuiltin("UpdateAddonRepos")
    mode = json_rpc("Settings.GetSettingValue", {"setting": "general.addonupdates"}).get("value")
    if mode == AUTO_INSTALL:
        # Kodi can also hold back updates for this add-on alone (its own Auto-update switch).
        dialog.ok("Kodi X-Ray", have + " Kodi is checking for it now and normally installs it within a "
                                       "minute or two. If it doesn\u2019t, open Add-ons \u2192 My Add-ons "
                                       "\u2192 Kodi X-Ray and choose Update.")
    else:
        dialog.ok("Kodi X-Ray", have + " Kodi’s add-on updates are set to notify only: open Add-ons "
                                       "→ My Add-ons → Kodi X-Ray and choose Update.")
    return True
