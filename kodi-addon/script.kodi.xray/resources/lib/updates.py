"""Check for Updates and See Changelog (owner, 2026-12-12: "Kodi should do the installing").

X-Ray reads the newest version in its Kodi repository. When there is a newer one it asks
Kodi to refresh its repositories right away (instead of at Kodi's daily check), so Kodi's
own installer installs it: Kodi stops the add-on, replaces the files and keeps its records.
X-Ray never replaces its own files.

Either way it first shows the changelog (owner, 2026-12-12): up to date, the one that came with
the installed add-on; with a newer version, what changed since the installed one, read from
GitHub (the add-on's own copy when GitHub can't be reached).
"""
import os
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
CHANGELOG_URL = "https://raw.githubusercontent.com/TheGed/kodi-xray/main/CHANGELOG.md"
CHANGELOG_FILE = "changelog.txt"  # in the add-on folder: CHANGELOG.md as it was at release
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


def changelog_sections(text):
    """[(heading, add-on version or None, body lines)] of a CHANGELOG.md, newest first."""
    sections = []
    for line in (text or "").splitlines():
        if line.startswith("## "):
            heading = line[3:].strip()
            found = re.match(r"Add-on (\d+(?:\.\d+)+)", heading)
            sections.append((heading, found.group(1) if found else None, []))
        elif sections:
            sections[-1][2].append(line)
    return sections


def _kodi_text(lines):
    """Markdown to Kodi's text viewer: bullets joined into one line each, bold and italic tags."""
    items, out = [], []
    for line in lines:
        if line.startswith("- "):
            items.append(line[2:].strip())
        elif line.strip() and items:
            items[-1] += " " + line.strip()
        elif line.strip():
            items.append(None)
            out.append(line.strip())
    text, plain = [], iter(out)
    for item in items:
        text.append(u"\u2022 " + item if item is not None else next(plain))
    joined = "\n".join(text)
    joined = re.sub(r"\*\*(.+?)\*\*", r"[B]\1[/B]", joined)
    joined = re.sub(r"(?<![\w*])\*(?!\s)(.+?)\*(?!\w)", r"[I]\1[/I]", joined)
    return joined.replace("`", "")


def changelog_text(markdown, newer_than=None, up_to=None):
    """The changelog for the text viewer: every section, or only those of add-on versions newer
    than `newer_than` (and engine or server notes between them). `up_to`: nothing newer than the
    installed version (a test copy of newer files must not show news it does not have)."""
    parts = []
    started = up_to is None
    for heading, version, lines in changelog_sections(markdown):
        if not started:
            if version and version_key(version) <= version_key(up_to):
                started = True
            else:
                continue
        if newer_than and version and version_key(version) <= version_key(newer_than):
            break
        parts.append("[B]{}[/B]\n{}".format(heading, _kodi_text(lines)))
    return "\n\n".join(parts)


def local_changelog():
    path = os.path.join(xbmcaddon.Addon().getAddonInfo("path"), CHANGELOG_FILE)
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except (IOError, OSError):
        return ""


def remote_changelog(timeout=10):
    try:
        request = urllib.request.Request(CHANGELOG_URL, headers={"User-Agent": "kodi-xray"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read().decode("utf-8", "replace")
    except Exception:
        return ""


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
        text = changelog_text(local_changelog(), up_to=installed)
        dialog.textviewer("Kodi X-Ray {} is up to date \u00b7 Changelog".format(installed),
                          text or "Kodi X-Ray is up to date ({}).".format(installed))
        return False
    have = "Kodi X-Ray {} is available (you have {}).".format(latest, installed)
    text = changelog_text(remote_changelog() or local_changelog(), newer_than=installed)
    if text:  # before Kodi is asked to install: it stops the add-on, dialogs and all
        dialog.textviewer("Kodi X-Ray {} \u00b7 What\u2019s New".format(latest), text)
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
