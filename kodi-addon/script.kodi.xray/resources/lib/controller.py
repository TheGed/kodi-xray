import base64
import hashlib
import json
import os
import urllib.parse
import queue
import re
import threading
import time
import uuid

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from . import space
from .api import ApiError, XRayApi, close_all
from .keymap import current_key, install_default_key, set_panel_keys, sync_key_name
from .engine import (MONITOR, STOP, Engine, download_engine, engine_asset, engine_version_number, installed_version,
                     internal_usable, stopping)
from .fileserver import FileServer, kodi_address
from .kodi import (
    CaptureError,
    android_surface_video,
    active_video_player_id,
    capture_video,
    current_media,
    json_rpc,
    play_pause,
    video_color,
    kodi_version,
    platform_name,
    playback_position,
)
from .overlay import create_overlay
from .theme import load_adapter


HOME = xbmcgui.Window(10000)
ENGINE = Engine()
FILES = FileServer()  # Picture source: Video file (runs only while that is the setting)
VIDEO_FILE_ENGINE = 13  # the first engine that reads the frame from the video file (/api/v1/xray/video)
CAST_TIMEOUT = 3.0  # All cast loads in the panel's key callback: a slow server must not hold it long
INFO_TIMEOUT = 6.0  # the Info screen waits for TMDb (first look at a person) in the same callback
NO_ENGINE_TOAST = "XRay.NoEngineNotified"  # Home property: once per Kodi session, not per service run


class Controller:
    def __init__(self):
        self.addon = xbmcaddon.Addon()
        self.client_id = self._client_id()
        self.generation = 0
        self._panel_keys = None  # unknown at start: the first tick removes a keymap left behind
        self._reload_keys_at = time.monotonic() + 10
        self.playback_generation = 0  # one per playback: session results of an earlier one are ignored
        self.session_warned = False   # one "unavailable" toast per outage (reset by a success)
        self.due_at = None
        self.results = queue.Queue()
        self.overlay = None
        self.last_people = []
        self.last_crew = []
        self._suppress_pause = False
        self.last_plugin = None   # add-on the user was last browsing (see _track_browsing)
        self.source = None        # "local", or the add-on id the playing video came from
        self.return_watch = None  # bring back the video after a person page in the Videos window
        self._browse_at = 0.0
        self.engine_signature = None  # settings the running engine was started with
        self.engine_starting = False
        self.engine_live = False
        self.engine_restarted_at = 0.0
        self.next_ping = 0.0
        self.retry_generation = None  # X-Ray request already retried once (never twice)
        self.retry_pending = False    # repeat it once the restarted engine answers
        self.loading = None           # cast photos still coming: the frame to ask about again
        self.last_payload = None
        self.engine_failures = 0      # in a row; at 2 automatic restarts stop (see _engine_failed)
        self.engine_notified = False  # one toast per run of failures
        self.engine_message = None    # why the engine last failed to start
        self._start_error_logged = False
        self.workers = set()
        self._adapter = None
        self._set_state("idle", active=False, count=0)

    def _client_id(self):
        label = xbmc.getInfoLabel("System.FriendlyName") or platform_name()
        return "{}-{}".format(label.replace(" ", "-").lower(), uuid.getnode())[:128]

    def settings(self):
        # A fresh Addon each time: an Addon object keeps the values it was made with, so the
        # service's own (made when Kodi started) never saw choices saved in Settings since.
        self.addon = xbmcaddon.Addon()
        api_token = self.addon.getSetting("api_token")
        if api_token == "__not_configured__":
            api_token = ""
        backend_url = self.addon.getSetting("backend_url").rstrip("/")
        if self.engine_mode() == "internal":
            backend_url, api_token = ENGINE.url, ENGINE.token
        return {
            "backend_url": backend_url,
            "api_token": api_token,
            "timeout": self._timeout(),
            "panel_style": self.addon.getSetting("panel_style") or "bottom",
            "match_score": self.addon.getSetting("match_score") or "percentage",
            "show_score": self._bool_setting("show_score", True),
            "panel_opacity": self._int_setting("panel_opacity", 90, 50, 100),
            "colours": self.addon.getSetting("colours") or "estuary",
            "show_character": self._bool_setting("show_character", True),
            "show_portrait": self._bool_setting("show_portrait", False),
            "show_unknown": self._bool_setting("show_unknown", False),
            "show_crew": self._bool_setting("show_crew", True),
            "face_outlines": self._bool_setting("face_outlines", False),
            "style_button": self.addon.getSetting("style_button"),
            "score_button": self.addon.getSetting("score_button"),
            "shortcut_keys": self.addon.getSetting("shortcut_keys") or "fkeys",
            # "screen": Kodi captures the paused picture. "file": the engine reads it from the
            # video file, which the add-on serves from Kodi (fileserver.py). Exactly one of the
            # two, as set: the other is never tried in its place.
            "frame_source": "file" if self.addon.getSetting("frame_source") == "file" else "screen",
            "person_page": self.person_target(),
            "info_first": self.info_first(),
            "info_open": self.info_open_button(),
            "info_titles": self.titles_open(),
            "now_title": self._now_title(),
            "key_name": current_key(),
            "portrait_cache_max": int(self.addon.getSetting("portrait_cache_max") or 100),
        }

    def _timeout(self):
        try:
            return max(1.0, float(self.addon.getSetting("timeout") or 10))
        except (TypeError, ValueError):
            return 10.0

    def engine_mode(self):
        """"internal" only when an engine can run here (installed, set by hand, or a
        build to download exists for this device); otherwise behave as external."""
        mode = self.addon.getSetting("engine_mode") or "internal"
        if mode == "external" or not internal_usable(self.addon.getSetting("engine_path")):
            return "external"
        return "internal"

    def _engine_settings(self):
        return (self.engine_mode(), self.addon.getSetting("engine_path"),
                self.addon.getSetting("engine_port") or "8789", self.addon.getSetting("tmdb_token"))

    def start_engine(self, force=False, quiet=False):
        """Start the internal engine (if selected) and wait for it in the background.
        True when the engine process was started.

        Kodi reports every saved setting (style, score, key names...) as a settings
        change: the engine only restarts when its own settings changed, or when
        forced because it stopped answering (also when the engine is dead or backing
        off: a dead engine is restarted by the ping or by using X-Ray).
        Never raises: a failure here must not end the service loop."""
        try:
            return self._start_engine(force, quiet)
        except Exception as exc:
            if not self._start_error_logged:
                self._start_error_logged = True
                xbmc.log("Kodi X-Ray: engine start failed: {!r}".format(exc), xbmc.LOGWARNING)
            self.engine_starting = False
            return False

    def _start_engine(self, force, quiet):
        self.addon = xbmcaddon.Addon()
        signature = self._engine_settings()
        if not force and signature == self.engine_signature:
            return False
        if signature != self.engine_signature:
            self._engine_reset()  # new engine settings: automatic restarts may try again
        self.engine_signature = signature
        # Any start in flight is replaced (its result is ignored by serial): every
        # return below without a new start must not leave "Engine starting…" behind.
        self.engine_live = self.engine_starting = False
        if self.engine_mode() != "internal":
            ENGINE.stop()
            if (self.addon.getSetting("engine_mode") or "internal") == "internal":
                self._no_engine_notice()
            return False
        self.engine_restarted_at = time.monotonic()
        try:
            port = int(signature[2])
        except ValueError:
            xbmc.log("Kodi X-Ray: engine port {!r} is not a number; using 8789".format(signature[2]),
                     xbmc.LOGWARNING)
            port = 8789
        error = ENGINE.start(self.addon.getSetting("engine_path"), port, signature[3])
        if error:
            xbmc.log("Kodi X-Ray: {}".format(error), xbmc.LOGWARNING)
            if stopping():
                return False
            if not self.addon.getSetting("engine_path") and engine_asset() and "not found" in error:
                # No dialog or download here: it would hold up the service loop.
                self.engine_message = "Face engine not installed: open Kodi X-Ray to get it"
            else:
                self.engine_message = "Engine not available: see Settings"
            self._engine_failed(self.engine_message, quiet=quiet)
            return False
        self.engine_starting = self.engine_live = True
        self.next_ping = time.monotonic() + 30
        # This start's own process, token and serial: another start may replace them.
        serial, process, token = ENGINE.serial, ENGINE.process, ENGINE.token

        def ready():
            ok = ENGINE.wait_ready(process=process, token=token)
            self.results.put(("engine", serial, ok, None))

        self._thread(ready, "kodi-xray-engine")
        return True

    def _no_engine_notice(self):
        """Internal is selected but there is no engine for this device: one toast per Kodi session."""
        if stopping() or HOME is None or HOME.getProperty(NO_ENGINE_TOAST) == "true":
            return
        HOME.setProperty(NO_ENGINE_TOAST, "true")
        self._notify("No face engine for this device. Use an X-Ray server on your network "
                     "(Settings \u2192 Setup).", warning=True, duration=8000)

    def _engine_reset(self):
        self.engine_failures = 0
        self.engine_notified = False

    def _engine_failed(self, message=None, quiet=False):
        """Count a failed engine start, an engine that never answered, or one found
        dead or replaced. After two in a row automatic restarts stop until the engine
        settings change or X-Ray is used again; one toast for the whole run."""
        self.engine_failures += 1
        if self.engine_failures == 2:
            xbmc.log("Kodi X-Ray: engine failed twice in a row; no more automatic restarts", xbmc.LOGWARNING)
            # A hung engine would otherwise stay (one without --idle-exit until Kodi exits).
            ENGINE.stop()
            self.engine_starting = False
        if quiet or self.engine_notified or not (message or self.engine_failures >= 2):
            return
        self.engine_notified = True
        self._notify(message or "Face engine keeps stopping. Details: engine.log in the add-on data folder.", warning=True)

    def _engine_ready(self, ok):
        self.engine_starting = False
        retry, self.retry_pending = self.retry_pending and self.retry_generation == self.generation, False
        if not ok:
            message = "Face engine didn\u2019t start. Details: engine.log in the add-on data folder."
            if not stopping():
                # A waiting X-Ray request always ends with this message, even
                # when the failure toast was already shown earlier in this run.
                self._engine_failed(message, quiet=retry)
                if retry:
                    self.engine_notified = True
                    self._notify(message, warning=True)
            if retry:
                self._set_state("unavailable", active=False, count=0)
            return
        if active_video_player_id() is not None:
            self.session_start()
        if retry and xbmc.getCondVisibility("Player.Paused"):
            self._request_scene()

    def _ping_engine(self):
        """Every 30 s: keeps an engine-v6 alive and notices a dead or replaced engine."""
        if not self.engine_live or self.engine_starting or self.engine_mode() != "internal" \
                or self.engine_failures >= 2 or HOME.getProperty("XRay.Downloading"):
            return  # downloading: on Windows the update ends the engine on purpose to swap it
        now = time.monotonic()
        if now < self.next_ping:
            return
        self.next_ping = now + 30
        serial, process, token = ENGINE.serial, ENGINE.process, ENGINE.token
        if not ENGINE.running():
            self.results.put(("ping", serial, "down", None))
            return
        self._thread(lambda: self.results.put(("ping", serial, ENGINE.check(token=token, process=process), None)),
                     "kodi-xray-ping")

    def _restart_engine(self, why, quiet=False):
        """True when the engine was started again, False when that failed, None when
        not tried (already starting, just restarted, or stopped after two failures)."""
        if self.engine_starting or time.monotonic() - self.engine_restarted_at < 20 \
                or self.engine_failures >= 2:
            return None
        xbmc.log("Kodi X-Ray: engine {}, restarting it".format(why), xbmc.LOGWARNING)
        return self.start_engine(force=True, quiet=quiet)

    @staticmethod
    def _engine_lost(error):
        """Only these mean our engine is gone or replaced; a timeout is a busy engine."""
        return isinstance(error, ApiError) and (error.refused or error.status == 401)

    def _thread(self, target, name):
        def run():
            try:
                target()
            finally:
                self.workers.discard(thread)

        thread = threading.Thread(target=run, name=name, daemon=True)
        self.workers.add(thread)
        thread.start()

    def _int_setting(self, setting_id, default, low, high):
        try:
            return max(low, min(high, int(self.addon.getSetting(setting_id))))
        except (TypeError, ValueError):
            return default

    def _bool_setting(self, setting_id, default):
        value = self.addon.getSetting(setting_id)
        if not value:
            return default
        return value.strip().lower() in ("true", "1", "yes", "on")

    def screen_mode(self):
        return self.settings()["frame_source"] != "file"

    @staticmethod
    def _live_tv():
        path = xbmc.getInfoLabel("Player.FilenameAndPath") or ""
        return path.lower().startswith("pvr://") or bool(xbmc.getInfoLabel("VideoPlayer.ChannelName"))

    def session_start(self):
        settings = self.settings()
        if self.engine_mode() == "external" and not (settings["backend_url"] and settings["api_token"]):
            return  # no server set up yet: nothing to warn about at every playback
        if self._live_tv():
            return  # Live TV has no cast to prepare
        # Never the file's path: it can hold a password or a stream token. In Video file mode
        # the engine gets the video from the add-on's file server instead.
        media = current_media(include_file=False)
        if not media:
            return
        payload = {
            "client_id": self.client_id,
            "kodi_version": kodi_version(),
            "platform": platform_name(),
            "media": media,
        }
        self._spawn("session", self.playback_generation, "/api/v1/session/start", payload)

    def pause(self, manual=False):
        if self._suppress_pause and not manual:
            # Pause issued by the X-Ray key itself; the frame is already captured.
            self._suppress_pause = False
            return
        self.close_overlay()
        if not manual and not self._bool_setting("auto_pause", False):
            return
        self.generation += 1
        debounce = 0 if manual else int(self.addon.getSetting("pause_debounce_ms") or 350)
        self.due_at = time.monotonic() + debounce / 1000.0
        self._set_state("waiting", active=False, count=0)

    def resume(self):
        self.generation += 1
        self.due_at = None
        self.close_overlay()
        self._set_state("idle", active=False, count=0)

    def seek(self):
        self.resume()
        if xbmc.getCondVisibility("Player.Paused"):
            self.pause()

    def stop(self):
        self.playback_generation += 1
        FILES.unshare()  # the video's address stops working with the playback
        self.resume()

    # -- where the video came from, for the Auto person page --------------
    APPS = {"plugin.video.pov": "pov", "plugin.video.fen": "fen", "plugin.video.umbrella": "umbrella",
            "plugin.video.themoviedb.helper": "tmdbhelper"}
    APP_IDS = {app: addon_id for addon_id, app in APPS.items()}
    PLUGIN = re.compile(r"plugin://([^/?]+)", re.I)

    def _track_browsing(self):
        """Remember the add-on being browsed: POV, Fen etc. play a resolved stream
        that carries no trace of the add-on, so this is the only reliable signal."""
        now = time.monotonic()
        if now - self._browse_at < 0.5 or xbmc.getCondVisibility("Window.IsActive(fullscreenvideo)"):
            return
        self._browse_at = now
        if xbmc.getCondVisibility("Window.IsMedia"):
            match = self.PLUGIN.match(xbmc.getInfoLabel("Container.FolderPath"))
            self.last_plugin = match.group(1).lower() if match else None
            return
        for info in ("ListItem.FolderPath", "ListItem.FileNameAndPath"):  # home-screen widgets
            match = self.PLUGIN.match(xbmc.getInfoLabel(info))
            if match:
                self.last_plugin = match.group(1).lower()
                return

    def detect_source(self):
        """"local" for anything Kodi plays itself (library, smb, nfs, disks, UPnP, ...),
        otherwise the add-on id (".strm" files and plugin:// paths name it)."""
        player_id = active_video_player_id()
        if player_id is None:
            return None
        item = json_rpc("Player.GetItem", {"playerid": player_id, "properties": ["file"]}).get("item", {})
        path = item.get("file") or ""
        match = self.PLUGIN.match(path)
        if match:
            return match.group(1).lower()
        if path.lower().endswith(".strm"):
            # A .strm file always counts as an add-on: it names the add-on, or holds a
            # stream URL that some add-on wrote (even when it is in the library).
            try:
                handle = xbmcvfs.File(path)
                match = self.PLUGIN.search(handle.read()[:2048])
                handle.close()
                if match:
                    return match.group(1).lower()
            except Exception:
                pass
            return self.last_plugin or "addon"
        if xbmc.getInfoLabel("VideoPlayer.DBID") or not re.match(r"https?://", path, re.I):
            return "local"
        return self.last_plugin or "addon"

    def playback_started(self):
        self.playback_generation += 1
        self.source = self.detect_source()
        self.return_watch = None
        xbmc.log("Kodi X-Ray: playing from {}".format(self.source), xbmc.LOGINFO)
        self.session_start()

    def _installed(self, app):
        return xbmc.getCondVisibility("System.HasAddon({})".format(self.APP_IDS[app]))

    def _first_app(self):
        return next((app for app in ("pov", "fen", "umbrella", "tmdbhelper") if self._installed(app)), None)

    def person_target(self):
        target = self.addon.getSetting("person_page") or "auto"
        if target != "auto":
            return target
        if self.source in (None, "local"):
            return self.addon.getSetting("person_page_local") or "library"
        app = self.APPS.get(self.source)
        if app and self._installed(app):
            return app
        return self._first_app() or "library"

    # -- X-Ray Info: OK on a person shows X-Ray's own Info screen first --------------
    APP_LABELS = {"pov": "POV", "fen": "Fen", "umbrella": "Umbrella", "tmdbhelper": "TMDb Helper"}
    TITLE_APPS = ("library", "pov", "fen", "tmdbhelper")  # a title page each of these is known to open

    def info_first(self):
        """The "Show X-Ray Info first" setting for the video playing now."""
        mode = self.addon.getSetting("info_first") or "off"
        if mode == "always":
            return True
        return mode == "local" and self.source in (None, "local")

    def info_open_button(self):
        """(label, usable) of the Info screen's Open button, None for no button ("Nothing")."""
        target = self.person_target()
        if target == "library":
            return ("Your Films", True)
        app = self.APP_LABELS.get(target)
        if not app:
            return None
        if self._installed(target):
            return ("Open in " + app, True)
        return (app + " Not Installed", False)

    @staticmethod
    def _now_title():
        """"The Martian (2015)", or the show's name for an episode: the Info screen's role line."""
        show = xbmc.getInfoLabel("VideoPlayer.TVShowTitle")
        if show:
            return show
        title, year = xbmc.getInfoLabel("VideoPlayer.Title"), xbmc.getInfoLabel("VideoPlayer.Year")
        return "{} ({})".format(title, year) if title and year else title

    def titles_open(self):
        target = self.person_target()
        return target in self.TITLE_APPS and (target == "library" or self._installed(target))

    def load_person_info(self, person_id, name):
        """The engine's Info data (engine-v10), None when it has none (older engine, no TMDb)."""
        settings = self.settings()
        api = XRayApi(settings["backend_url"], settings["api_token"], min(settings["timeout"], INFO_TIMEOUT))
        query = {"name": name or ""}
        exclude = self._current_titles()
        if exclude:
            query["exclude"] = ",".join(exclude)
        path = "/api/v1/people/{}/info?{}".format(
            urllib.parse.quote(str(person_id or "-"), safe=":"), urllib.parse.urlencode(query))
        try:
            return api.get(path)
        except ApiError as exc:
            xbmc.log("Kodi X-Ray: person info unavailable: {}".format(exc), xbmc.LOGINFO)
            return None

    def _current_titles(self):
        """"movie:<id>" / "tv:<id>" of the title playing: never offered as a Known For title."""
        media = (self.last_payload or {}).get("media") or {}
        found = []
        movie = (media.get("unique_ids") or {}).get("tmdb")
        show = (media.get("show_unique_ids") or {}).get("tmdb")
        if movie and media.get("media_type") != "episode":
            found.append("movie:{}".format(movie))
        if show:
            found.append("tv:{}".format(show))
        return found

    def open_title(self, media_type, tmdb_id, title, year=None):
        """A Known For title in the chosen person page: its extras / details page."""
        target = self.person_target()
        kind = "tv" if media_type == "tv" else "movie"
        if target == "library":
            if not self._open_title_in_library(kind, title, year):
                self._notify("{} isn’t in your library".format(title))
            return
        if target in ("pov", "fen"):
            addon_id = self.APP_IDS[target]
            if self._missing(addon_id, self.APP_LABELS[target]):
                return
            # POV's own extras window (a dialog: the panel stays underneath, Back returns to Info).
            # Fen names the type media_type, POV mediatype: both are sent.
            mediatype = "tvshow" if kind == "tv" else "movie"
            params = {"mode": "extras_menu_choice", "mediatype": mediatype, "media_type": mediatype,
                      "tmdb_id": str(tmdb_id)}
            xbmc.executebuiltin("RunPlugin(plugin://{}/?{})".format(addon_id, urllib.parse.urlencode(params)))
        elif target == "tmdbhelper":
            if self._missing("plugin.video.themoviedb.helper", "TMDb Helper"):
                return
            params = {"info": "details", "tmdb_type": kind, "tmdb_id": str(tmdb_id)}
            self._open_videos("plugin://plugin.video.themoviedb.helper/?" + urllib.parse.urlencode(params),
                              "plugin://plugin.video.themoviedb.helper")

    def _open_title_in_library(self, kind, title, year):
        """The film or show in Kodi's own library view. False when it is not there."""
        if not title:
            return False
        method, key = (("VideoLibrary.GetTVShows", "tvshows") if kind == "tv"
                       else ("VideoLibrary.GetMovies", "movies"))
        response = json_rpc(method, {"filter": {"field": "title", "operator": "is", "value": title},
                                     "properties": ["year"]}) or {}
        items = response.get(key) or []
        if year:
            items = [item for item in items if not item.get("year") or abs(int(item["year"]) - int(year)) <= 1]
        if not items:
            return False
        rules = [{"field": "title", "operator": "is", "value": [title]}]
        years = sorted({str(item["year"]) for item in items if item.get("year")})
        if year and years:
            # Only the matched film or show: Dune (2021), not Dune (1984) as well.
            rules.append({"field": "year", "operator": "is", "value": years})
        xsp = json.dumps({"rules": {"and": rules}, "type": key})
        self._open_videos("videodb://{}/titles/?xsp={}".format(key, urllib.parse.quote(xsp)), "videodb://")
        return True

    def _watch_return(self):
        watch = self.return_watch
        if not watch:
            return
        age = time.monotonic() - watch["at"]
        if age > 1800 or not xbmc.getCondVisibility("Player.HasVideo"):
            self.return_watch = None
            return
        fullscreen = xbmc.getCondVisibility("Window.IsActive(fullscreenvideo)")
        if not fullscreen:
            watch["left"] = True
        elif watch.get("left"):
            # Back on the video (Back from the page, however quick: the owner was back within a
            # second, before the page was ever seen here): the panel as it was.
            self.return_watch = None
            self._reopen = watch.get("panel")
            return
        if not watch["seen"] and age > 20:
            # The person page never opened (add-on error, nothing found): back to the video.
            self.return_watch = None
            if not xbmc.getCondVisibility("Window.IsActive(fullscreenvideo)"):
                xbmc.executebuiltin("ActivateWindow(fullscreenvideo)")
            self._reopen = watch.get("panel")
            return
        in_page = (xbmc.getCondVisibility("Window.IsActive(videos)")
                   and xbmc.getInfoLabel("Container.FolderPath").startswith(watch["prefix"]))
        if in_page:
            watch["seen"] = True
        elif watch["seen"] and not xbmc.getCondVisibility("Window.IsActive(fullscreenvideo)"):
            # Back from the person page: return to the paused video, not Kodi's Videos menu,
            # and to the panel as it was (the owner, 2026-12-12: "our UI shouldn't go").
            self.return_watch = None
            xbmc.executebuiltin("ActivateWindow(fullscreenvideo)")
            self._reopen = watch.get("panel")

    _reopen = None
    REOPEN_WAIT = 10.0

    def _reopen_tick(self):
        """Show the panel again once the paused video is back on screen."""
        pending = self._reopen
        if not pending:
            return
        if self.overlay is not None or not xbmc.getCondVisibility("Player.HasVideo"):
            self._reopen = None  # a new panel is up already, or the video has ended
            return
        if not xbmc.getCondVisibility("Window.IsActive(fullscreenvideo)"):
            if time.monotonic() - pending["at"] > self.REOPEN_WAIT:
                self._reopen = None
            return
        self._reopen = None
        if not xbmc.getCondVisibility("Player.Paused"):
            return  # playing on: the panel belonged to the paused frame
        self._show(pending["result"])
        if self.overlay is not None and hasattr(self.overlay, "restore"):
            self.overlay.restore(pending["state"])

    def _open_videos(self, url, prefix):
        panel = None
        overlay, result = self.overlay, getattr(self, "_last_result", None)
        if overlay is not None and result is not None and hasattr(overlay, "snapshot"):
            panel = {"result": result, "state": overlay.snapshot(), "at": time.monotonic()}
        self.close_overlay()
        self._set_state("ready", active=False, count=0)
        self.return_watch = {"prefix": prefix, "seen": False, "at": time.monotonic(), "panel": panel}
        xbmc.executebuiltin('ActivateWindow(Videos,"{}",return)'.format(url))

    LOADING_EVERY, LOADING_GIVE_UP = 3.0, 120.0

    def tick(self):
        self._sync_panel_keys()
        if self._reload_keys_at and time.monotonic() >= self._reload_keys_at:
            # Once more, a while after the start: a reload asked for while Kodi was installing
            # this add-on's update was not carried out (CB1, 1.0.6.1), and Kodi kept the old keys.
            self._reload_keys_at = None
            xbmc.executebuiltin("Action(reloadkeymaps)")
        self._track_browsing()
        self._watch_return()
        self._reopen_tick()
        self._loading_tick()
        if HOME.getProperty("XRay.RestartEngine") == "true":
            HOME.clearProperty("XRay.RestartEngine")
            self._engine_reset()
            self.start_engine(force=True)  # a new engine was installed
        if HOME.getProperty("XRay.Maintenance"):
            self._maintenance(HOME.getProperty("XRay.Maintenance"))
        self._engine_update_tick()
        if HOME.getProperty("XRay.Manual") == "true":
            HOME.clearProperty("XRay.Manual")
            if not self._just_resumed():
                self.manual_trigger()
        self._ping_engine()
        if self.overlay:
            if self._adapter is None:
                self._adapter = load_adapter()
            if not xbmc.getCondVisibility(self._adapter.visibility_condition()):
                self.close_overlay()
        if self.due_at is not None and time.monotonic() >= self.due_at:
            self.due_at = None
            self._request_scene()
        while True:
            try:
                kind, generation, result, error = self.results.get_nowait()
            except queue.Empty:
                break
            if kind in ("engine", "ping") and generation != ENGINE.serial:
                continue  # about an engine that has been started again since (serial)
            if kind == "engine":
                self._engine_ready(result)
                continue
            if kind == "ping":
                if result == "ok":
                    self._engine_reset()
                elif result == "busy":
                    pass  # answered too slowly: busy analysing, not gone
                else:
                    self._engine_failed()
                    self._restart_engine("not answering ({})".format(result))
                continue
            if kind == "session":
                if generation != self.playback_generation:
                    continue  # about an earlier playback
                if error:
                    xbmc.log("Kodi X-Ray: session start failed: {}".format(error), xbmc.LOGWARNING)
                    if not self.session_warned and not stopping():
                        self.session_warned = True  # once per outage
                        self._notify(self._error_message(error, "Face recognition unavailable"), warning=True)
                else:
                    self.session_warned = False
                    HOME.setProperty("XRay.Ready", "true")
                    queued = (result or {}).get("gallery_queued", 0)
                    if queued and self.loading is None:
                        # Only when photos are really being fetched (first time for a title), and
                        # not over the loading panel, which already shows the progress.
                        self._notify("Getting cast photos ({})…".format(queued), duration=3000, progress=True)
                continue
            if generation != self.generation or not xbmc.getCondVisibility("Player.Paused"):
                continue
            if error:
                xbmc.log("Kodi X-Ray: request failed: {}".format(error), xbmc.LOGWARNING)
                restarted = None
                if self.engine_mode() == "internal" and self.retry_generation != self.generation \
                        and self._engine_lost(error):
                    if self.engine_starting:
                        # Pressed while the engine is still starting (Kodi just
                        # started, or a restart): wait for it, _engine_ready repeats
                        # the request (or ends it with the real failure).
                        self.retry_generation = self.generation
                        self.retry_pending = True
                        self._notify("Engine starting…", duration=3000, progress=True)
                        continue
                    restarted = self._restart_engine("failed a request", quiet=True)
                if restarted:
                    # One retry on a fresh engine instead of "Face analysis failed",
                    # and only one per X-Ray request.
                    self.retry_generation = self.generation
                    self.retry_pending = True
                    self._notify("Engine restarting\u2026", duration=3000, progress=True)
                    continue
                self._set_state("unavailable", active=False, count=0)
                if restarted is None:
                    self._notify(self._error_message(error, "Face analysis failed"), warning=True)
                else:
                    self._notify(self.engine_message or "Engine not available: see Settings", warning=True)
                continue
            # The panel itself says who was found: no toast on top of it.
            self.session_warned = False
            if int((result or {}).get("gallery_queued") or 0) and self._loading_step(result):
                continue
            self.loading = None
            self._show(result)

    # -- F5 before the cast photos are in: a loading panel, then the real one ------------
    # -- automatic engine update ---------------------------------------------------
    ENGINE_CHECK_FIRST, ENGINE_CHECK_EVERY = 120.0, 24 * 3600.0

    def _engine_update_tick(self):
        """Settings > Update face engine automatically (on by default): 2 minutes after the service
        starts (so also after an add-on update) and then once a day, a newer engine build is
        fetched in the background while nothing plays, and the engine restarts once nothing plays."""
        now = time.monotonic()
        state = self.__dict__.setdefault("_engine_update", {"next": now + self.ENGINE_CHECK_FIRST,
                                                             "thread": None, "ready": None})
        playing = active_video_player_id() is not None
        if state["ready"] and not playing and self.overlay is None:
            tag, state["ready"] = state["ready"], None
            HOME.setProperty("XRay.RestartEngine", "true")
            self._notify("Face engine updated ({})".format(tag), progress=True)
        if now < state["next"] or (state["thread"] is not None and state["thread"].is_alive()):
            return
        state["next"] = now + self.ENGINE_CHECK_EVERY
        if (playing or self.overlay is not None or not self._bool_setting("auto_update_engine", True)
                or self.engine_mode() != "internal" or not installed_version()
                or HOME.getProperty("XRay.Downloading")):
            if playing or self.overlay is not None:
                state["next"] = now + 600  # busy: try again in 10 minutes
            return

        def work():
            monitor = MONITOR
            HOME.setProperty("XRay.Downloading", "true")
            try:
                result, message = download_engine(lambda _percent: monitor.abortRequested())
            except Exception as exc:
                result, message = "error", repr(exc)
            finally:
                HOME.clearProperty("XRay.Downloading")
            xbmc.log("Kodi X-Ray: automatic engine update: {} ({})".format(result, message), xbmc.LOGINFO)
            if result == "installed":
                state["ready"] = installed_version() or "new build"

        state["thread"] = threading.Thread(target=work, name="xray-engine-update", daemon=True)
        state["thread"].start()

    def _maintenance(self, action):
        """Settings / start page asked to clear saved data or remove the engine: stop the engine
        first (its files and database are in use), delete, start again when there is still one."""
        from . import maintenance

        HOME.clearProperty("XRay.Maintenance")
        if action not in maintenance.ACTIONS:
            return
        self.close_overlay()
        self.loading = None
        try:
            ENGINE.stop(wait=2)
        except Exception:
            pass
        maintenance.perform(action)
        self.__dict__.pop("_cast_cache", None)
        self.engine_signature = None
        xbmc.log("Kodi X-Ray: maintenance {} done".format(action), xbmc.LOGINFO)
        if action == "clear_data" and self.engine_mode() == "internal":
            self.start_engine(force=True, quiet=True)
        HOME.setProperty("XRay.MaintenanceDone", action)

    def _loading_step(self, result):
        """Show (or update) the loading panel and ask again in a few seconds. False when it is
        time to show what there is (given up, or asked to)."""
        now = time.monotonic()
        loading = self.loading
        if loading is None or loading["generation"] != self.generation:
            if not self.last_payload:
                return False
            loading = self.loading = {"generation": self.generation, "started": now, "payload": self.last_payload,
                                      "endpoint": getattr(self, "last_endpoint", None) or "/api/v1/xray/frame"}
        if now - loading["started"] > self.LOADING_GIVE_UP:
            return False
        loading["last"] = result
        loading["next_at"] = now + self.LOADING_EVERY
        ready, queued = int(result.get("gallery_ready") or 0), int(result.get("gallery_queued") or 0)
        overlay = self.overlay
        if overlay is not None and getattr(overlay, "view", None) == "loading" and not overlay.closed:
            overlay.update_loading(ready, queued)
            return True
        self.close_overlay()
        if stopping():
            return True
        self._adapter = load_adapter()
        self._close_osd()
        self.overlay = create_overlay({"loading": (ready, queued), "people": [], "crew": []},
                                      self._adapter, self.settings())
        self.overlay.show()
        self.overlay.activate(self.open_person, self._overlay_closed)
        self.overlay.on_show_now = self._loading_show_now
        self._set_state("loading", active=True, count=0)
        return True

    def _loading_tick(self):
        loading = self.loading
        if not loading or loading.get("next_at") is None or time.monotonic() < loading["next_at"]:
            return
        if loading["generation"] != self.generation or self.overlay is None \
                or not xbmc.getCondVisibility("Player.Paused"):
            self.loading = None  # closed, played on, or a new press
            return
        loading["next_at"] = None  # until this answer is back
        self._spawn("xray", self.generation, loading.get("endpoint") or "/api/v1/xray/frame", loading["payload"])

    def _loading_show_now(self):
        loading, self.loading = self.loading, None
        if loading and loading.get("last") is not None:
            self._show(loading["last"])

    def _error_message(self, error, default):
        """An actionable toast for a failed request; `default` when there is nothing better to say.
        Server texts only in external mode: the internal engine has its own messages."""
        if not isinstance(error, ApiError):
            return default
        if error.status == 502:
            return "The face engine couldn\u2019t read the video from Kodi. Set Picture source to Screen."
        if error.status == 404 and not self.screen_mode():
            return "Picture source Video file needs a newer X-Ray server. Update it, or use Screen."
        if error.status == 422:
            return "The server can\u2019t read this picture source. Set Picture source to Screen."
        if self.engine_mode() != "external":
            return default
        if error.kind == "token":
            return "Enter your server\u2019s access token in Settings."
        if error.kind in ("refused", "unreachable"):
            return "Can\u2019t reach your X-Ray server. Check the server address."
        if error.status == 401:
            return "Your X-Ray server rejected the access token."
        if error.kind == "timeout":
            return "The X-Ray server took too long. Try a longer timeout."
        return default

    def _warn_low_space(self):
        """Once per Kodi session: the device is nearly full, so X-Ray clears its oldest saved data."""
        if getattr(self, "_space_warned", False) or not space.low():
            return
        self._space_warned = True
        self._notify("Under 300 MB free: X-Ray is clearing its oldest saved photos to make room.",
                     warning=True, duration=6000)

    def _notify(self, message, warning=False, duration=None, progress=False):
        if progress and not self._bool_setting("progress_toasts", True):
            xbmc.log("Kodi X-Ray: quiet: {}".format(message), xbmc.LOGINFO)  # Progress messages are off
            return
        icon = xbmcgui.NOTIFICATION_WARNING if warning else xbmcgui.NOTIFICATION_INFO
        duration = duration or (3000 if warning else 1800)
        xbmc.log("Kodi X-Ray: toast: {}".format(message), xbmc.LOGINFO)  # what the user saw, for support
        xbmcgui.Dialog().notification("Kodi X-Ray", message, icon, duration, False)

    def _just_resumed(self, window=1.5):
        """The panel's Play (F4/blue) resumed playback a moment ago: the same key press, seen by
        Kodi's keymap too, is not a new X-Ray press."""
        try:
            return time.time() - float(HOME.getProperty("XRay.ResumedAt") or 0) < window
        except ValueError:
            return False

    def manual_trigger(self):
        """X-Ray key: first press pauses and shows who is on screen; a second
        press while the panel is up resumes playback. People are chosen on
        the panel itself with the arrows and OK."""
        if self.overlay:
            # Panel already up: the X-Ray key resumes playback.
            self.close_overlay()
            if xbmc.getCondVisibility("Player.Paused"):
                play_pause(True)
            return
        if active_video_player_id() is None or not xbmc.getCondVisibility("VideoPlayer.IsFullscreen"):
            return
        if self.engine_failures >= 2:
            self._engine_reset()  # automatic restarts had stopped: the user asks, one more attempt
        self.close_overlay()
        # The seek bar/OSD would hide the panel at once; the capture is
        # video-only, so closing it does not change the frame.
        self._close_osd()
        if not xbmc.getCondVisibility("Player.Paused"):
            self._suppress_pause = True
            play_pause(False)
            MONITOR.waitForAbort(0.15)  # let the paused frame settle
        if not self.screen_mode():
            self.pause(manual=True)
            return
        self.generation += 1
        self.due_at = None
        # No "Capturing frame…" toast: "Analysing faces…" follows at once (one toast per press).
        self._capture_and_send()

    def sync_file_server(self):
        """The video file server runs exactly while Picture source is Video file: on this
        device's address only for the engine here, on the network for a server."""
        settings = self.settings()
        if settings["frame_source"] != "file":
            FILES.stop()
            return
        try:
            FILES.start("127.0.0.1" if self.engine_mode() == "internal" else "0.0.0.0")
        except OSError as exc:
            xbmc.log("Kodi X-Ray: video file server failed: {}".format(exc), xbmc.LOGWARNING)

    def _request_scene(self):
        if self.screen_mode():
            FILES.stop()
            self._capture_and_send()
            return
        self._request_from_file()

    def _request_from_file(self):
        """Picture source: Video file. The engine reads the paused frame from the video, which
        the add-on serves from Kodi; nothing is captured."""
        settings = self.settings()
        if self.engine_mode() == "internal" and not self.addon.getSetting("engine_path") \
                and engine_version_number() < VIDEO_FILE_ENGINE:
            self._set_state("unavailable", active=False, count=0)
            self._notify("Picture source Video file needs a newer face engine: "
                         "Settings \u2192 Update face engine", warning=True, duration=6000)
            return
        if self._live_tv():
            self._set_state("unavailable", active=False, count=0)
            self._notify("Live TV has no video file: set Picture source to Screen", warning=True)
            return
        media = current_media(include_file=True)
        if not media:
            return
        path = media.pop("file", "")
        self.sync_file_server()
        try:
            kodi_ip = "127.0.0.1" if self.engine_mode() == "internal" else kodi_address(settings["backend_url"])
            address, port = FILES.share(path)
        except (OSError, RuntimeError, IndexError) as exc:
            xbmc.log("Kodi X-Ray: video file server: {}".format(exc), xbmc.LOGWARNING)
            self._set_state("unavailable", active=False, count=0)
            self._notify("Couldn\u2019t share the video with the face engine", warning=True)
            return
        payload = {
            "client_id": self.client_id,
            "media": media,
            "playback": {"position": playback_position()},
            "video_url": "http://{}:{}{}".format(kodi_ip, port, address),
            "color": video_color(),
        }
        self._warn_low_space()
        self.last_payload, self.last_endpoint, self.loading = payload, "/api/v1/xray/video", None
        self._notify("Analysing faces\u2026", duration=1000, progress=True)
        self._set_state("analyzing", active=False, count=0)
        self._spawn("xray", self.generation, "/api/v1/xray/video", payload)

    def _capture_and_send(self):
        try:
            image, width, height = capture_video()
        except (CaptureError, RuntimeError) as exc:
            xbmc.log("Kodi X-Ray: {}".format(exc), xbmc.LOGWARNING)
            self._set_state("unavailable", active=False, count=0)
            if android_surface_video():
                xbmc.log("Kodi X-Ray: MediaCodec (Surface) is on: Kodi can't capture the picture", xbmc.LOGWARNING)
                self._notify("Kodi can\u2019t capture video played with MediaCodec (Surface). "
                             "Set Picture source to Video file, or turn Surface off.", warning=True, duration=10000)
            else:
                self._notify("Couldn\u2019t capture the frame", warning=True)
            return
        media = current_media(include_file=False)
        if not media:
            return
        self._warn_low_space()
        payload = {
            "client_id": self.client_id,
            "media": media,
            "playback": {"position": playback_position()},
            "image": base64.b64encode(image).decode("ascii"),
            "pixel_format": "bgra",
            "width": width,
            "height": height,
            "color": video_color(),
        }
        self.last_payload, self.last_endpoint, self.loading = payload, "/api/v1/xray/frame", None
        self._notify("Analysing faces…", duration=1000, progress=True)
        self._set_state("analyzing", active=False, count=0)
        self._spawn("xray", self.generation, "/api/v1/xray/frame", payload)

    def open_person(self, person_id, name):
        target = self.person_target()
        if target == "library" and not self._open_in_library(name):
            fallback = self._first_app() if (self.addon.getSetting("person_page") or "auto") == "auto" else None
            if not fallback:
                self._notify("{} isn\u2019t in your library".format(name))
                return
            target = fallback
        if target == "pov":
            self._open_in_pov(person_id, name)
        elif target == "fen":
            self._open_in_fen(person_id, name)
        elif target == "umbrella":
            self._open_in_umbrella(person_id, name)
        elif target == "tmdbhelper":
            self._open_in_tmdbhelper(person_id, name)

    def _open_in_pov(self, person_id, name):
        if person_id and str(person_id).startswith("tmdb:"):
            params = {"mode": "person_data_dialog", "actor_id": str(person_id)[5:]}
        else:
            params = {"mode": "person_data_dialog", "query": name}
        # The panel stays up underneath POV's page so Back returns to it.
        if not xbmc.getCondVisibility("System.HasAddon(plugin.video.pov)"):
            self._notify("POV isn’t installed: change “When I select a person” in the settings", warning=True)
            return
        xbmc.executebuiltin(
            "RunPlugin(plugin://plugin.video.pov/?{})".format(urllib.parse.urlencode(params))
        )

    def _missing(self, addon_id, label):
        if xbmc.getCondVisibility("System.HasAddon({})".format(addon_id)):
            return False
        self._notify("{} isn’t installed: change “When I select a person” in the settings".format(label),
                     warning=True)
        return True

    def _open_in_fen(self, person_id, name):
        # Fen's own people window (dialog): the panel stays underneath.
        if self._missing("plugin.video.fen", "Fen"):
            return
        params = {"mode": "person_menu_choice", "actor_name": name}
        if person_id and str(person_id).startswith("tmdb:"):
            params["actor_id"] = str(person_id)[5:]
        else:
            params["query"] = name
        xbmc.executebuiltin("RunPlugin(plugin://plugin.video.fen/?{})".format(urllib.parse.urlencode(params)))

    def _open_in_umbrella(self, person_id, name):
        """Umbrella's film list for the person (TMDb credits), as its own people search does."""
        if self._missing("plugin.video.umbrella", "Umbrella"):
            return
        try:
            alt = xbmcaddon.Addon("plugin.video.umbrella").getSetting("tmdb.baseaddress") == "true"
        except RuntimeError:
            alt = False
        base = "https://api.tmdb.org/3/" if alt else "https://api.themoviedb.org/3/"
        if person_id and str(person_id).startswith("tmdb:"):
            # "%s" is filled in by Umbrella with its own API key.
            url = base + "person/{}/movie_credits?&api_key=%s".format(str(person_id)[5:])
            params = {"action": "movies", "url": url, "folderName": name}
        else:
            url = base + "search/person?api_key=%s&query={}&language=en-US&page=1&include_adult=true".format(
                urllib.parse.quote_plus(name))
            params = {"action": "moviePersons", "url": url}
        self._open_videos("plugin://plugin.video.umbrella/?" + urllib.parse.urlencode(params),
                          "plugin://plugin.video.umbrella")

    def _open_in_tmdbhelper(self, person_id, name):
        """TMDb Helper: the person's films and shows (works with any skin)."""
        if self._missing("plugin.video.themoviedb.helper", "TMDb Helper"):
            return
        params = {"info": "stars_in_both", "tmdb_type": "person"}
        if person_id and str(person_id).startswith("tmdb:"):
            params["tmdb_id"] = str(person_id)[5:]
        elif name:  # library cast has no TMDb id: TMDb Helper looks the name up itself
            params["query"] = name
        else:
            self._notify("No TMDb id for {}".format(name), warning=True)
            return
        self._open_videos("plugin://plugin.video.themoviedb.helper/?" + urllib.parse.urlencode(params),
                          "plugin://plugin.video.themoviedb.helper")

    def _open_in_library(self, name):
        """Kodi's own view: films and shows in the library with this person. False if none."""
        if not name:
            return False
        found = {}
        for kind, method, key in (("movies", "VideoLibrary.GetMovies", "movies"),
                                  ("tvshows", "VideoLibrary.GetTVShows", "tvshows")):
            rule = {"or": [{"field": "actor", "operator": "is", "value": name},
                           {"field": "director", "operator": "is", "value": name},
                           {"field": "writers", "operator": "is", "value": name}]}
            if kind == "tvshows":
                rule = {"or": [rule["or"][0], rule["or"][1]]}  # shows have no writer filter
            response = json_rpc(method, {"filter": rule, "limits": {"start": 0, "end": 1}})
            found[kind] = (response or {}).get("limits", {}).get("total", 0)
        if not any(found.values()):
            return False
        kind = "movies" if found["movies"] else "tvshows"
        rules = [{"field": "actor", "operator": "is", "value": [name]},
                 {"field": "director", "operator": "is", "value": [name]}]
        if kind == "movies":
            rules.append({"field": "writers", "operator": "is", "value": [name]})
        xsp = json.dumps({"rules": {"or": rules}, "type": kind})
        url = "videodb://{}/titles/?xsp={}".format(kind, urllib.parse.quote(xsp))
        # Leaving full-screen video: the panel closes, playback stays paused.
        self._open_videos(url, "videodb://")
        return True

    def _spawn(self, kind, generation, path, payload):
        settings = self.settings()

        def work():
            try:
                if not settings["api_token"]:
                    raise ApiError("API token is not configured", kind="token")
                # Session start looks up TMDb credits and aliases (several
                # seconds on a new title); the pause request itself is fast.
                # Video file: decoding one 4K HEVC frame on a small CPU takes several seconds.
                timeout = max(settings["timeout"], 30) if kind == "session" or path == "/api/v1/xray/video" \
                    else settings["timeout"]
                api = XRayApi(settings["backend_url"], settings["api_token"], timeout)
                result = api.post(path, payload)
                if kind == "xray" and self._bool_setting("debug_logging", False):
                    xbmc.log("Kodi X-Ray: result {} people, {} unknown, {} ms: {}".format(
                        len(result.get("people", [])), result.get("unknown_faces", 0), result.get("latency_ms"),
                        [(p.get("actor", {}).get("name"), p.get("similarity"), p.get("accepted"))
                         for p in result.get("people", [])]), xbmc.LOGINFO)
                if kind == "xray" and settings["show_portrait"]:
                    self._add_portraits(api, result, settings["portrait_cache_max"])
                self.results.put((kind, generation, result, None))
            except Exception as exc:
                self.results.put((kind, generation, None, exc))  # the error itself: see _engine_lost

        self._thread(work, "kodi-xray-{}".format(kind))

    @classmethod
    def _add_portraits(cls, api, result, cache_max=100):
        """The panel's photos are a cache: the most recently used `cache_max` are kept. Short of
        space, the oldest go first, one at a time, before a new one is saved."""
        portrait_dir = xbmcvfs.translatePath("special://profile/addon_data/script.kodi.xray/portraits")
        os.makedirs(portrait_dir, exist_ok=True)
        for person in result.get("people", []):
            actor_id = person.get("actor", {}).get("id")
            if not actor_id:
                continue
            name = hashlib.sha256(str(actor_id).encode("utf-8")).hexdigest() + ".jpg"
            target = os.path.join(portrait_dir, name)
            try:
                if os.path.isfile(target):
                    os.utime(target)  # mark as recently used
                else:
                    make_room(portrait_dir)
                    api.download_portrait(actor_id, target)
                person["portrait"] = target
            except (ApiError, OSError):
                continue
        prune_portraits(portrait_dir, cache_max)

    @staticmethod
    def _close_osd():
        for osd in ("videoosd", "seekbar"):
            if xbmc.getCondVisibility("Window.IsActive({})".format(osd)):
                xbmc.executebuiltin("Dialog.Close({},true)".format(osd))

    def _show(self, result):
        self.close_overlay()
        if stopping():
            return  # never open a window while Kodi is stopping the service
        # A mouse moved while the faces were checked opens Kodi's OSD over the video (the owner,
        # 2026-12-12: no panel then): close it again before drawing.
        self._close_osd()
        people = result.get("people", [])
        crew = result.get("crew", []) if self._bool_setting("show_crew", True) else []
        result["crew"] = crew
        # Always a panel, even with nobody found: it says so and offers All cast.
        self._adapter = load_adapter()
        self.overlay = create_overlay(result, self._adapter, self.settings())
        self.overlay.show()
        if stopping():
            self.close_overlay()  # the overlay's close() takes its abort path while stopping
            return
        media_key = result.get("media_key", "")
        self.overlay.activate(self.open_person, self._overlay_closed,
                              (lambda fresh=False: self._load_cast(media_key, fresh)) if media_key else None,
                              info_loader=self.load_person_info, on_title=self.open_title)
        self.last_people = people
        self.last_crew = crew
        self._last_result = result  # to bring the panel back after a page in Kodi's library
        self._set_state("ready", active=True, count=len(people))
        HOME.setProperty("XRay.MediaKey", result.get("media_key", ""))

    def _load_cast(self, media_key, fresh=False):
        """Cast lists for the All cast view (fetched on demand, cached per title): the engine's
        whole answer (cast, scope, the whole series). `fresh` asks again (series photo count)."""
        cache = self.__dict__.setdefault("_cast_cache", {})
        if fresh or media_key not in cache:
            settings = self.settings()
            api = XRayApi(settings["backend_url"], settings["api_token"], min(settings["timeout"], CAST_TIMEOUT))
            cache.clear()
            cache[media_key] = api.get(
                "/api/v1/media/{}/cast".format(urllib.parse.quote(media_key, safe=""))
            )
        return cache[media_key]

    def _overlay_closed(self, overlay):
        # Back/OK on the panel closes it from Kodi's input thread.
        if self.overlay is overlay:
            self.overlay = None
            self.last_people = []
            self.last_crew = []
            self._set_state("ready", active=False, count=0)

    def _sync_panel_keys(self):
        """The colour buttons are the panel's while it is open and while the faces are checked
        for it (owner, 2026-12-12: a press during "Analysing" opened Kodi's TV or Music window)."""
        want = self.overlay is not None or HOME.getProperty("XRay.State") == "analyzing"
        if want != self._panel_keys:
            self._panel_keys = want
            try:
                set_panel_keys(want)
            except OSError as exc:
                xbmc.log("Kodi X-Ray: panel keys not {}: {}".format("set" if want else "removed", exc),
                         xbmc.LOGWARNING)

    def close_overlay(self):
        if self.overlay:
            try:
                self.overlay.close()
            except RuntimeError:
                pass
            self.overlay = None
        self.last_people = []
        self.last_crew = []

    @staticmethod
    def _set_state(state, active, count):
        home = HOME
        if home is None:
            return  # service already stopped: a late panel callback
        home.setProperty("XRay.State", state)
        home.setProperty("XRay.Active", "true" if active else "false")
        home.setProperty("XRay.Count", str(count))
        if not active:
            home.clearProperty("XRay.MediaKey")


def make_room(portrait_dir):
    """Short of space: delete the least recently used photos until there is room or none is
    left. A photo used in the last minute (on the panel being built) stays."""
    if not space.low(portrait_dir):
        return
    try:
        files = [os.path.join(portrait_dir, name) for name in os.listdir(portrait_dir) if name.endswith(".jpg")]
        files.sort(key=os.path.getmtime)
        recent = time.time() - 60
        for path in files:
            if os.path.getmtime(path) >= recent or not space.low(portrait_dir):
                return
            os.remove(path)
    except OSError:
        pass


def prune_portraits(portrait_dir, keep):
    """Keep only the `keep` most recently used portraits (small Kodi boxes)."""
    try:
        files = [os.path.join(portrait_dir, name) for name in os.listdir(portrait_dir) if name.endswith(".jpg")]
        files.sort(key=os.path.getmtime, reverse=True)
        for path in files[max(1, keep):]:
            os.remove(path)
    except OSError:
        pass


class XRayPlayer(xbmc.Player):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller

    def onAVStarted(self):
        self.controller.playback_started()

    def onPlayBackPaused(self):
        self.controller.pause()

    def onPlayBackResumed(self):
        self.controller.resume()

    def onPlayBackSeek(self, _time, _seek_offset):
        self.controller.seek()

    def onPlayBackStopped(self):
        self.controller.stop()

    def onPlayBackEnded(self):
        self.controller.stop()


def install_engine(force=False):
    """Install or update the engine with a progress dialog. Returns an error text or None."""
    dialog = xbmcgui.DialogProgress()
    dialog.create("Kodi X-Ray", "Checking for the face engine\u2026")

    monitor = MONITOR

    def progress(percent):
        dialog.update(percent, "Downloading the face engine\u2026")
        return dialog.iscanceled() or monitor.abortRequested()

    HOME.setProperty("XRay.Downloading", "true")
    try:
        state, message = download_engine(progress, force=force)
    finally:
        HOME.clearProperty("XRay.Downloading")
        dialog.close()
    if state == "installed":
        HOME.setProperty("XRay.RestartEngine", "true")  # picked up by the service
    if state == "cancelled" or monitor.abortRequested():
        return None  # the user cancelled, or Kodi is stopping: never a modal dialog then
    if state == "installed":
        xbmcgui.Dialog().notification("Kodi X-Ray", message, xbmcgui.NOTIFICATION_INFO, 4000)
    else:
        xbmcgui.Dialog().ok("Kodi X-Ray", message)
    return message if state == "error" else None


class XRayMonitor(xbmc.Monitor):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller

    def onSettingsChanged(self):
        # Also fired by the panel saving its style or score: start_engine only
        # restarts when the engine mode, path, port or TMDb key changed.
        self.controller.start_engine()
        self.controller.sync_file_server()  # on or off with Picture source, at once


def migrate_settings(addon):
    """0.8.x: Panel layout/theme became Panel style; face boxes became Face outlines.
    0.9.3: the Compact strip style is gone; it becomes the Bottom panel."""
    if addon.getSetting("panel_style") == "compact":
        addon.setSetting("panel_style", "bottom")
    if addon.getSetting("style_migrated") == "true":
        return
    if addon.getSetting("display_mode") == "inline":
        addon.setSetting("panel_style", "faces")
    if addon.getSetting("debug_overlay") == "true":
        addon.setSetting("face_outlines", "true")
    addon.setSetting("style_migrated", "true")


def run_service():
    controller = Controller()
    try:
        migrate_settings(controller.addon)
    except Exception as exc:
        xbmc.log("Kodi X-Ray: settings migration skipped: {}".format(exc), xbmc.LOGWARNING)
    monitor = XRayMonitor(controller)
    player = XRayPlayer(controller)
    HOME.setProperty("XRay.Service", "true")
    try:
        install_default_key(controller.addon)
        sync_key_name()
    except Exception as exc:  # never block the service on this
        xbmc.log("Kodi X-Ray: default key not installed: {}".format(exc), xbmc.LOGWARNING)
    controller.start_engine()
    controller.sync_file_server()
    try:
        # In internal mode the engine thread starts the session once it answers.
        if active_video_player_id() is not None and controller.engine_mode() != "internal":
            controller.session_start()
            if xbmc.getCondVisibility("Player.Paused"):
                controller.pause()
        tick_error = None
        while not monitor.abortRequested():
            try:
                controller.tick()
            except Exception as exc:  # one failing step must not end the service
                if repr(exc) != tick_error:
                    tick_error = repr(exc)
                    xbmc.log("Kodi X-Ray: service step failed: {}".format(tick_error), xbmc.LOGWARNING)
            if _wait(monitor, controller.overlay is not None):
                break
    finally:
        _shutdown(controller)


def _wait(monitor, panel_open):
    """0.1 s between service steps. Kodi runs the panel's key callbacks only between the slices of
    a wait (up to 100 ms each), so while the panel is up the wait is cut in 20 ms slices: a key
    lands within a slice instead of up to 100 ms later (most felt at 23.976/24/25 Hz, where every
    shown change already waits for a slower frame)."""
    if not panel_open:
        return monitor.waitForAbort(0.1)
    for _ in range(5):
        if monitor.waitForAbort(0.02):
            return True
    return False


def _shutdown(controller):
    """Kodi kills a service that takes 5 s and then waits for all its threads,
    so everything here ends quickly and in this order. Each step has its own
    try: an error in one must not skip the thread join or ENGINE.stop.
    BaseException: the kill arrives as SystemExit and must not skip a step;
    the shutdown trace is always disarmed (its watchdog repeats forever)."""
    global HOME
    STOP.set()
    trace = _arm_shutdown_trace()
    try:
        started = time.monotonic()

        def log(text):
            try:
                xbmc.log("Kodi X-Ray: stop {} at {:.0f} ms".format(text, (time.monotonic() - started) * 1000),
                         xbmc.LOGINFO)
            except BaseException:
                pass

        # The panel's key dialog goes first: if Kodi kills the script before it is
        # closed, the invisible dialog stays open and swallows every key.
        for name, step in (("panel", controller.close_overlay),
                           ("keys", lambda: set_panel_keys(False)),  # Kodi's colour buttons back
                           ("engine", ENGINE.terminate),  # also ends requests to the local engine at once
                           ("files", FILES.stop),
                           ("requests", close_all)):      # and to an external server
            try:
                step()
            except BaseException:
                pass
            log(name)
        try:
            deadline = time.monotonic() + 1.5
            for thread in list(controller.workers):
                thread.join(max(0.0, deadline - time.monotonic()))
        except BaseException:
            pass
        try:
            ENGINE.stop(wait=0.3)
        except BaseException:
            pass
        try:
            HOME.clearProperty("XRay.Service")
            HOME.setProperty("XRay.Active", "false")
            HOME.setProperty("XRay.Count", "0")
        except BaseException:
            pass
        log("done")
    finally:
        _disarm_shutdown_trace(trace)
        HOME = None


def _arm_shutdown_trace():
    """If stopping hangs, every thread's Python stack goes to addon_data/shutdown-trace.log
    (after 2 s, then every 2 s), so one hang shows exactly where it is stuck."""
    try:
        import faulthandler

        folder = xbmcvfs.translatePath("special://profile/addon_data/script.kodi.xray")
        handle = open(os.path.join(folder, "shutdown-trace.log"), "w")
        faulthandler.dump_traceback_later(2, repeat=True, file=handle)
        return handle
    except Exception:
        return None


def _disarm_shutdown_trace(handle):
    try:
        import faulthandler

        faulthandler.cancel_dump_traceback_later()
        if handle:
            handle.close()
    except Exception:
        pass


def run_manual():
    """X-Ray key or add-on run over a video: the service does the work. Without the
    service a second controller here would start a second engine, so only say so."""
    if HOME.getProperty("XRay.Service") == "true":
        HOME.setProperty("XRay.Manual", "true")
        return
    if MONITOR.abortRequested():
        return
    xbmcgui.Dialog().notification(
        "Kodi X-Ray", "X-Ray service isn\u2019t running. Restart Kodi or re-enable the add-on.",
        xbmcgui.NOTIFICATION_WARNING, 5000, False)
