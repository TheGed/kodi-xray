"""Apply device defaults before the service or start page writes any settings."""
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree

import xbmcaddon
import xbmcvfs

from .engine import ADDON_DATA, internal_usable
from . import engine, setup_profile, space


def device_check(addon, download_size=None):
    """Local facts for both setup paths. No release request or attempt to start an engine."""
    if not engine.internal_supported():
        return {"internal": "unsupported"}
    custom = addon.getSetting("engine_path")
    path = custom or engine.default_engine_path()
    if Path(path).is_file():
        # An installed binary still needs a model check before finishing setup.
        return {"internal": "installed"}
    if custom:
        return {"internal": "missing_path"}
    if not engine.engine_asset():
        return {"internal": "unsupported"}
    free = space.free(engine.engine_dir())
    if free is None or type(download_size) is not int or download_size <= 0:
        return {"internal": "unknown_space", "available": free}
    needed = space.engine_need(download_size)
    return {"internal": "download" if free >= needed else "insufficient_space",
            "available": free, "needed": needed, "shortfall": max(0, needed - free)}


def _read_settings(path):
    try:
        root = ElementTree.parse(path).getroot()
    except FileNotFoundError:
        return ElementTree.Element("settings")
    if root.tag != "settings":
        raise ValueError("Invalid Kodi settings root")
    return root


def _restore_picture_source(settings):
    addon = xbmcaddon.Addon()
    if addon.getSetting("frame_source") == "auto":
        # Kodi resolves a previous default="true" to the *new* default in memory.
        # Preserve the previous choice from disk before any setSetting rewrites it.
        saved = settings.find("./setting[@id='frame_source']")
        if saved is not None and saved.text in ("screen", "file"):
            addon.setSetting("frame_source", saved.text)


def _device_defaults():
    addon = xbmcaddon.Addon()
    if addon.getSetting("engine_mode") != "external" and not internal_usable(addon.getSetting("engine_path")):
        addon.setSetting("engine_mode", "external")


def _retire_shared_access(folder, settings):
    """Only remove the retired server credential, never a TMDb key or a user preference."""
    saved = settings.findtext("./setting[@id='api_token']")
    if saved or xbmcaddon.Addon().getSetting("api_token"):
        xbmcaddon.Addon().setSetting("api_token", "")
        if (xbmcaddon.Addon().getSetting("api_token")
                or _read_settings(folder / "settings.xml").findtext("./setting[@id='api_token']")):
            raise OSError("Could not retire the old X-Ray server credential")
    # Remove only known obsolete files from the old shared-token implementation.
    # Refuse links. Never recurse into a trust directory or delete device grants.
    for path in (folder / "trust" / "manual.json", folder / "external-engine.json"):
        if path.is_symlink() or path.parent.resolve() != folder.resolve() / path.parent.relative_to(folder):
            raise OSError("Unexpected X-Ray profile path")
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def read_setup_progress():
    """Read the current checkpoint without starting setup or seeding preferences."""
    folder = Path(xbmcvfs.translatePath(ADDON_DATA))
    if folder.is_absolute() and (folder / setup_profile.STATE_FILE).is_file():
        return setup_profile.read_profile(folder)
    return setup_profile.UNKNOWN


def setup_progress(*, verified=False, step=None, expected=None, save=None, edit_complete=False):
    """Advance one checkpoint if the phone or a newer action hasn't changed it."""
    folder = Path(xbmcvfs.translatePath(ADDON_DATA))
    if not folder.is_absolute():
        return setup_profile.UNKNOWN
    try:
        with setup_profile.profile_lock(folder):
            current = read_setup_progress()
            if current.stage in (setup_profile.Stage.UNKNOWN, setup_profile.Stage.UPGRADED):
                return setup_profile.UNKNOWN
            if expected is not None and current != expected:
                return current
            if current.stage == setup_profile.Stage.COMPLETE and edit_complete:
                if save is not None and not save():
                    return setup_profile.UNKNOWN
                return current
            updated = current.finish(verified=True) if verified is True else current.start()
            if step is not None and updated.stage == setup_profile.Stage.IN_PROGRESS:
                if save is not None and not save():
                    return setup_profile.UNKNOWN
                updated = replace(updated, step=setup_profile.Step(step))
            if updated != current:
                setup_profile.write_profile(folder, updated)
            return updated
    except OSError:
        return setup_profile.UNKNOWN


@contextmanager
def native_setup_lock():
    """Only one native Home/wizard, while the phone may still progress the profile."""
    folder = Path(xbmcvfs.translatePath(ADDON_DATA))
    if not folder.is_absolute():
        yield False
        return
    with ExitStack() as stack:
        try:
            stack.enter_context(setup_profile.profile_lock(
                folder, timeout=0, name=setup_profile.TEMP_PREFIX + "native.lock"))
        except OSError:
            yield False
        else:
            yield True


def apply_defaults(service_setup=None):
    folder = Path(xbmcvfs.translatePath(ADDON_DATA))
    keymaps = Path(xbmcvfs.translatePath("special://profile/keymaps"))
    if not folder.is_absolute() or not keymaps.is_absolute():
        return setup_profile.UNKNOWN
    previous = tuple(keymaps / name for name in ("xray.xml", "xray-android.xml", "xray-panel.xml",
                                                 "zz-xray-panel.xml", "zzz-xray-panel.xml"))
    try:
        with setup_profile.profile_lock(folder):
            profile = setup_profile.read_profile(folder, previous)
            if profile.stage == setup_profile.Stage.UNKNOWN:
                return profile
            # Restore a saved Picture source before any new setting can rewrite the complete XML.
            settings = _read_settings(folder / "settings.xml")
            _restore_picture_source(settings)
            if profile.stage == setup_profile.Stage.UPGRADED:
                _retire_shared_access(folder, settings)
                profile = setup_profile.Profile(setup_profile.Stage.PENDING)
                setup_profile.write_profile(folder, profile)
            elif not (folder / setup_profile.STATE_FILE).exists():
                setup_profile.write_profile(folder, profile)
            profile = setup_profile.seed_defaults(folder, profile, xbmcaddon.Addon, _read_settings)
            if profile.stage == setup_profile.Stage.FRESH and not profile.setup_action:
                return profile
            _device_defaults()
            if service_setup:
                service_setup()
            return profile
    except (ImportError, OSError, ValueError, ElementTree.ParseError):
        return setup_profile.UNKNOWN
