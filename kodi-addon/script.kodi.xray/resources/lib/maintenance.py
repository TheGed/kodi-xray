"""Storage on this device: clear saved data, remove the face engine.

Both are offered in Settings (next to "Download or update Internal engine") and on the
add-on's start page ("Storage", with the sizes). The engine belongs to the service,
so the service stops it and deletes the files; this module asks and waits.
"""
import os
import shutil

import xbmc
import xbmcgui
import xbmcvfs

from . import space
from .engine import ADDON_DATA, engine_home

PROPERTY, DONE = "XRay.Maintenance", "XRay.MaintenanceDone"
ACTIONS = ("clear_data", "remove_engine")


def _base():
    return xbmcvfs.translatePath(ADDON_DATA)


def paths(action):
    """What each action deletes: saved data (the engine's database, cast photos and
    analyses, and the panel's portraits), or the engine program itself."""
    if action == "clear_data":
        return [os.path.join(engine_home(), "engine-data"), os.path.join(_base(), "portraits")]
    return [os.path.join(engine_home(), "engine")]


def size(action):
    total = 0
    for root in paths(action):
        for folder, _dirs, files in os.walk(root):
            for name in files:
                path = os.path.join(folder, name)
                if os.path.islink(path):
                    continue  # the engine links some libraries to others: count each file once
                try:
                    total += os.path.getsize(path)
                except OSError:
                    pass
    return total


def human(count):
    if count >= 1 << 30:
        return "{:.1f} GB".format(count / float(1 << 30))
    if count >= 1 << 20:
        return "{:.0f} MB".format(count / float(1 << 20))
    return "{:.0f} KB".format(count / 1024.0) if count else "0 MB"


def perform(action):
    """Delete the files (called by the service once the engine has stopped). Returns the
    folders that are still there (a file in use on Windows): empty when all went."""
    left = []
    for root in paths(action):
        shutil.rmtree(root, ignore_errors=True)
        if os.path.exists(root):
            left.append(root)
    return left


ANALYSES_DROPPED = ".analyses-dropped-1.0.7.4"


def drop_saved_analyses_once():
    """Once, after the update to 1.0.7.4: the engine's saved answers (not its cast photos or face
    data) go. From 1.0.7 to 1.0.7.3 the Screen picture was taken with X-Ray's dock open, and on
    LibreELEC the picture holds it: the dock's crew photos were saved as faces on screen (owner,
    2026-12-13). Run before the engine starts. The number of answers deleted, or None when it
    was done before or could not be done now (tried again at the next start)."""
    base = _base()
    mark = os.path.join(base, ANALYSES_DROPPED)
    if os.path.exists(mark):
        return None
    database = os.path.join(engine_home(), "engine-data", "xray.db")
    removed = 0
    if os.path.isfile(database):
        import sqlite3

        try:
            connection = sqlite3.connect(database, timeout=10)
            try:
                connection.execute("PRAGMA foreign_keys=ON")  # their detections go with them
                removed = connection.execute("DELETE FROM analyses").rowcount
                connection.commit()
            finally:
                connection.close()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                xbmc.log("Kodi X-Ray: saved answers not cleared yet: {}".format(exc), xbmc.LOGWARNING)
                return None
    try:
        with open(mark, "w", encoding="utf-8") as handle:
            handle.write("1.0.7.4")
    except OSError:
        return None
    if removed:
        xbmc.log("Kodi X-Ray: {} saved answers cleared once (1.0.7.4)".format(removed), xbmc.LOGINFO)
    return removed


def summary():
    """For the start page: "Face engine 280 MB · Saved data 4 MB · 11.9 GB free"."""
    text = "Internal engine {} \u00b7 Saved data {}".format(human(size("remove_engine")), human(size("clear_data")))
    left = space.free(engine_home())
    if left is None:
        return text
    return text + " \u00b7 " + ("Only {} free".format(human(left)) if left < space.LOW else "{} free".format(human(left)))


QUESTIONS = {
    "clear_data": ("Clear saved data ({size})?",
                   "Cast photos and recognition data are deleted. They are fetched again the next time "
                   "you use X-Ray on a title, which takes a little longer once."),
    "remove_engine": ("Remove the Internal engine ({size})?",
                      "X-Ray on this device stops working until you choose “Download or update face "
                      "engine” again. Saved data is kept. An X-Ray server on your network still works."),
}
DONE_TEXT = {"clear_data": "Saved data cleared", "remove_engine": "Internal engine removed"}


FAILED = ":failed"  # the service's answer when files stayed (DONE is the action, or action + this)
SERVICE = "XRay.Service"  # set while the add-on's service runs
TAKE_WAIT, DONE_WAIT = 15, 120  # seconds for the service to take the request, and to finish it


def _wait(home, action, monitor):
    """True: done. False: the service tried and files stayed. None: not confirmed (Kodi is
    stopping, or the service never answered). Deleting is the service's job while it runs:
    it owns the engine, and the engine's database is open (review #1)."""
    for step in range(int(DONE_WAIT / 0.2)):
        answer = home.getProperty(DONE)
        if answer == action:
            return True
        if answer == action + FAILED:
            return False
        if monitor.waitForAbort(0.2):
            return None
        if home.getProperty(PROPERTY) != action or step < int(TAKE_WAIT / 0.2):
            continue  # taken (deleting now), or the service gets a moment to see the request
        if home.getProperty(SERVICE) == "true":
            continue  # running but busy: it takes the request when its tick comes
        # No service (add-on disabled?): nothing owns the engine. End any engine still running on
        # this data, then delete here.
        home.clearProperty(PROPERTY)
        from .engine import Engine, kill_stale_engines
        try:
            kill_stale_engines(Engine._pid_path(), Engine._data_dir())
        except Exception as exc:
            xbmc.log("Kodi X-Ray: stale engine not ended: {!r}".format(exc), xbmc.LOGWARNING)
        return not perform(action)
    if home.getProperty(PROPERTY) == action:
        home.clearProperty(PROPERTY)  # never taken: withdrawn, so it does not run later by surprise
    return None


def run(action):
    """Ask, let the service do it, say how it went. True when done."""
    if action not in ACTIONS:
        return False
    amount = size(action)
    if action == "remove_engine" and not amount:
        xbmcgui.Dialog().ok("Kodi X-Ray", "No Internal engine is installed on this device.")
        return False
    title, text = QUESTIONS[action]
    if not xbmcgui.Dialog().yesno("Kodi X-Ray", "{}\n{}".format(title.format(size=human(amount)), text)):
        return False
    home = xbmcgui.Window(10000)
    home.clearProperty(DONE)
    home.setProperty(PROPERTY, action)
    from .engine import MONITOR as monitor

    outcome = _wait(home, action, monitor)
    home.clearProperty(DONE)
    if outcome:
        xbmc.log("Kodi X-Ray: {} ({})".format(DONE_TEXT[action], human(amount)), xbmc.LOGINFO)  # the page shows it
        return True
    if outcome is False:
        xbmc.log("Kodi X-Ray: {} failed: files in use".format(action), xbmc.LOGWARNING)
        xbmcgui.Dialog().ok("Kodi X-Ray", "Some files could not be deleted because they are in use. "
                                          "Restart Kodi and try again.")
    elif not monitor.abortRequested():
        xbmc.log("Kodi X-Ray: {} not confirmed by the service".format(action), xbmc.LOGWARNING)
        xbmcgui.Dialog().ok("Kodi X-Ray", "X-Ray did not answer, so nothing was deleted. Try again in a minute.")
    return False
