import hashlib
import json
import math
import os
import urllib.parse
import queue
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from . import server_profiles
from . import diagnostics, external_engine, frame_pack, space, surface
from .automatic import Preference
from .connection import Checks
from .api import RAW_FRAME, ApiError, FrameImage, XRayApi, close_all
from .keymap import current_key, install_default_key, set_panel_keys, sync_key_name
from .engine import (MONITOR, STOP, Engine, download_engine, end_download, engine_asset, engine_version_number, installed_version,
                     internal_usable, stopping)
from .fileserver import FileServer, kodi_address
from .kodi import (
    CaptureError,
    android_surface_video,
    active_video_player_id,
    capture_video,
    current_media,
    display_aspect,
    forget_item,
    json_rpc,
    play_pause,
    video_color,
    kodi_version,
    platform_name,
    playback_position,
    playing_item,
    picture_source,
    release_date,
    surface_color,
)
from .overlay import PANEL_PROPERTY, create_overlay
from .result_motion import MAX_SWEEPS, pending_faces
from .theme import load_adapter


HOME = xbmcgui.Window(10000)
ENGINE = Engine()
FILES = FileServer()  # Video file, including on demand for Automatic
VIDEO_FILE_ENGINE = 13  # the first engine that reads the frame from the video file (/api/v1/xray/video)
PACKED_FRAME_ENGINE = 30  # the first engine that takes the frame as PNG strips (frame_pack)
RAW_FRAME_ENGINE = 29  # the first engine that takes the frame's own bytes (api.RAW_FRAME)
CAST_TIMEOUT = 3.0  # All cast loads in the panel's key callback: a slow server must not hold it long
INFO_TIMEOUT = 6.0  # the Info screen waits for TMDb (first look at a person) in the same callback
NO_ENGINE_TOAST = "XRay.NoEngineNotified"  # Home property: once per Kodi session, not per service run


def _ms(seconds):
    return None if seconds is None else int(round(seconds * 1000))


def frame_digest(image, samples=4096):
    """Debug log only: SHA-256 prefix of the exact BGRA bytes sent, and their mean luma from a
    sparse subsample (C-level slices, never a Python loop over every pixel)."""
    step = max(1, len(image) // 4 // samples) * 4
    blue, green, red = image[0::step], image[1::step], image[2::step]
    count = min(len(blue), len(green), len(red)) or 1
    luma = (299 * sum(red[:count]) + 587 * sum(green[:count]) + 114 * sum(blue[:count])) / (1000.0 * count)
    return hashlib.sha256(image).hexdigest()[:12], round(luma, 1)


class _AnalysisTiming:
    """One debug timeline per press. Stage totals are mutually exclusive."""

    def __init__(self, generation, requested_at):
        self.generation = generation
        self.stage, self.since = "prepare", requested_at
        self.totals = dict.fromkeys(("prepare", "capture", "gallery_wait", "credits_wait", "retry_wait",
                                    "match", "roundtrip", "portraits", "panel"), 0.0)

    def switch(self, stage, now):
        self.totals[self.stage] += now - self.since
        self.stage, self.since = stage, now

    def add_match(self, roundtrip, portraits):
        self.totals["roundtrip"] += roundtrip
        self.totals["portraits"] += portraits

    def report(self, now):
        self.switch("panel", now)
        # API and portrait work are inside the match window. The balance includes
        # dispatch, result queue and service work, including interim UI during a match.
        totals = self.totals.copy()
        totals["match_other"] = max(0.0, totals.pop("match") - totals["roundtrip"] - totals["portraits"])
        return ", ".join("{}={:.1f}".format(stage, seconds * 1000) for stage, seconds in totals.items())


class Controller:
    def __init__(self):
        self.addon = xbmcaddon.Addon()
        self.client_id = self._client_id()
        self.setup_required = False
        self.generation = 0
        self._finished_generation = None
        self._press = None            # the generation of the last X-Ray press
        self._press_again = False     # a seek ended during that press: ask again (see seek)
        self._seeked = False          # no picture taken since the last seek (see CAPTURE_SEEK_WAIT)
        self._analysing = None
        self._analysis_requested = None
        self._analysis_timing = None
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
        self.engine_wait_failed = False
        self.engine_restarted_at = 0.0
        self.engine_idle_at = None    # internal engine: stopped at this time when nothing plays (1.2.0)
        self.open_video = None        # (playback generation, video_url, backend_url, token)
        self._video_lock = threading.Lock()
        self._playing = False
        self._source_settings = self._source_signature()
        self._web_ui = self.addon.getSetting("web_ui") != "false"
        self._mark_web_ui()
        self.connection = Checks(HOME, self.addon)
        self._server_limit = self._cache_mb("cache_server_mb")
        self._server_limit_edited = False
        self._external_offer_checking = False
        self.next_ping = 0.0
        self.retry_generation = None  # X-Ray request already retried once (never twice)
        self.retry_pending = False    # repeat it once the restarted engine answers
        self._session_pending = self._session_ready = self._session_retried = False
        self.last_payload = None
        self.engine_failures = 0      # in a row; at 2 automatic restarts stop (see _engine_failed)
        self.engine_notified = False  # one toast per run of failures
        self.engine_message = None    # why the engine last failed to start
        self._start_error_logged = False
        self.workers = set()
        self.told = []                # what X-Ray said to the user lately, on its panel (tests, support)
        self._adapter = None
        self._set_state("idle", active=False, count=0)

    def _client_id(self):
        label = xbmc.getInfoLabel("System.FriendlyName") or platform_name()
        return "{}-{}".format(label.replace(" ", "-").lower(), uuid.getnode())[:128]

    def settings(self):
        # A fresh Addon each time: an Addon object keeps the values it was made with, so the
        # service's own (made when Kodi started) never saw choices saved in Settings since.
        self.addon = xbmcaddon.Addon()
        api_token = server_profiles.credential_for(self.addon)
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
            "match_details_show": self.addon.getSetting("match_details_show") or "both",
            "panel_opacity": self._int_setting("panel_opacity", 90, 50, 100),
            "colours": self.addon.getSetting("colours") or "estuary",
            "show_character": self._bool_setting("show_character", True),
            "show_portrait": self._bool_setting("show_portrait", True),
            "show_unknown": self._bool_setting("show_unknown", False),
            "show_crew": self._bool_setting("show_crew", True),
            "face_outlines": self._bool_setting("face_outlines", False),
            "style_button": self.addon.getSetting("style_button"),
            "score_button": self.addon.getSetting("score_button"),
            "shortcut_keys": self.addon.getSetting("shortcut_keys") or "fkeys",
            "frame_source": picture_source(self.addon),
            "person_page": self.person_target(),
            "info_first": self.info_first(),
            "info_open": self.info_open_button(),
            "info_titles": self.titles_open(),
            "now_title": self._now_title(),
            "key_name": current_key(),
            "photo_cache_bytes": self.photo_cache_bytes(),
        }

    # -- the cache limit in MB (owner, 2026-12-12) -------------------------------------------------
    # One setting: this device's cache with the engine on it (the engine's data and the panel's
    # photos), the server's with a server (the panel's photos then keep a small share here).
    PHOTO_SHARE, SERVER_MODE_PHOTOS_MB, MIN_CACHE_MB, MAX_CACHE_MB = 0.1, 10, 10, 200
    MIN_DEVICE_CACHE_MB = 20  # the engine's 10 MB at least, and the photos' share (review)

    def _cache_mb(self, setting_id, addon=None):
        least = self.MIN_DEVICE_CACHE_MB if setting_id == "cache_device_mb" else self.MIN_CACHE_MB
        try:
            return min(self.MAX_CACHE_MB, max(least, int((addon or self.addon).getSetting(setting_id) or 100)))
        except ValueError:
            return 100

    def photo_cache_bytes(self):
        if self.engine_mode() == "internal":
            return max(2, int(self._cache_mb("cache_device_mb") * self.PHOTO_SHARE)) << 20
        return self.SERVER_MODE_PHOTOS_MB << 20

    def _cache_sync_tick(self):
        """Sends the cache limit to the engine (or, with a server, first reads the server's: every
        Kodi device that uses it shows the same). In a thread of its own, one at a time; tried
        again while the engine is still starting. The engine answers what it set: at most what
        its disk holds, and that is written back to the setting."""
        state = self.__dict__.setdefault("_cache_sync", {"thread": None, "next": 0.0, "done": None,
                                                         "server": None, "old": False})  # server: its URL once read
        if state["thread"] is not None and state["thread"].is_alive():
            return
        mode = self.engine_mode()
        if mode == "external" and (not self._playing or not self.addon.getSetting("backend_url")
                                   or server_profiles.credential_for(self.addon) in ("", "__not_configured__")):
            return  # 1.2.1: an idle cache query would wake the server
        if mode == "internal" and not self._can_send():
            return  # stopped while nothing plays (1.2.0), or not up yet: asked once it answers
        setting = "cache_device_mb" if mode == "internal" else "cache_server_mb"
        wanted = self._cache_mb(setting)
        # The engine started again (an update, a restart): it is asked again (CB1, 1.0.7.1: the
        # engine 15 it started with said "no cache setting", and engine 16 was never asked).
        key = (mode, self.addon.getSetting("backend_url").rstrip("/") if mode != "internal" else "", wanted,
               self.engine_restarted_at if mode == "internal" else server_profiles.credential_for(self.addon))
        # A backoff belongs to the engine that answered (review #14): a 404 from engine 15 must
        # not hold back the engine 16 that replaced it, nor another server.
        engine = (key[0], key[1], key[3])
        if key == state["done"] or (state.get("next_for") == engine and time.monotonic() < state["next"]):
            return
        photos_mb = self.photo_cache_bytes() >> 20 if mode == "internal" else 0
        engine_mb = max(self.MIN_CACHE_MB, wanted - photos_mb)
        pull = mode != "internal" and state["server"] != engine and not self._server_limit_edited

        settings = self.settings()  # one snapshot for the whole exchange (review 2.8)
        if (mode != self.engine_mode() or self._cache_mb(setting) != wanted or
                (mode != "internal" and (settings["backend_url"], settings["api_token"]) != (key[1], key[3]))):
            return  # the settings changed between the two reads: next tick
        serial = ENGINE.serial

        def still_current(addon):
            if self._mode_for(addon) != mode:
                return False
            if mode == "internal":
                return serial == ENGINE.serial and self._can_send()
            return (addon.getSetting("backend_url").rstrip("/"), server_profiles.credential_for(addon)) == (key[1], key[3])

        def work():
            try:
                if not still_current(xbmcaddon.Addon()):
                    return
                api = XRayApi(settings["backend_url"], settings["api_token"], 3)
                if pull:
                    answer = api.get("/api/v1/cache")
                    if int((answer or {}).get("limit_mb") or 0) > self.MAX_CACHE_MB:
                        # set before the setting's top (200 MB) existed: brought down to it
                        if not still_current(xbmcaddon.Addon()):
                            return
                        answer = api.put("/api/v1/cache", {"limit_mb": self.MAX_CACHE_MB})
                else:
                    answer = api.put("/api/v1/cache", {"limit_mb": engine_mb})
            except ApiError as exc:
                if exc.status == 404:  # an engine before 16: asked again in an hour (a server update)
                    if not state["old"]:
                        xbmc.log("Kodi X-Ray: the engine has no cache setting (before engine 16)", xbmc.LOGINFO)
                    state["old"], state["next"] = True, time.monotonic() + 3600
                else:
                    state["next"] = time.monotonic() + 15  # not up yet: again soon
                state["next_for"] = engine
                return
            except Exception as exc:
                xbmc.log("Kodi X-Ray: cache limit not set: {!r}".format(exc), xbmc.LOGDEBUG)
                state["next"], state["next_for"] = time.monotonic() + 15, engine
                return
            limit = int((answer or {}).get("limit_mb") or engine_mb)
            fresh = xbmcaddon.Addon()
            if not still_current(fresh):
                return
            diagnostics.record_cache(fresh, mode, limit, (answer or {}).get("used_mb"))
            shown = limit + photos_mb
            shown = min(self.MAX_CACHE_MB, max(self.MIN_DEVICE_CACHE_MB if mode == "internal"
                                               else self.MIN_CACHE_MB, shown))
            if mode != "internal":
                state["server"] = engine
                if self._cache_mb(setting, fresh) == wanted:
                    self._server_limit = shown
                    self._server_limit_edited = False
            xbmc.log("Kodi X-Ray: cache limit {} MB on the {} ({} MB used, at most {} MB)".format(
                limit, "server" if mode != "internal" else "engine", (answer or {}).get("used_mb"),
                (answer or {}).get("max_mb")), xbmc.LOGINFO)
            state["old"] = False
            state["done"] = (key[0], key[1], shown, key[3])
            fresh = xbmcaddon.Addon()
            if shown != wanted and still_current(fresh) and self._cache_mb(setting, fresh) == wanted:
                fresh.setSetting(setting, str(shown))  # not if the owner changed it meanwhile (review 2.8)

        def tracked():
            try:
                work()
            finally:
                self.workers.discard(threading.current_thread())

        state["thread"] = threading.Thread(target=tracked, name="xray-cache-limit", daemon=True)
        self.workers.add(state["thread"])  # stopping waits for it like the others (review 2.8)
        state["thread"].start()

    def _timeout(self):
        try:
            return max(1.0, float(self.addon.getSetting("timeout") or 10))
        except (TypeError, ValueError):
            return 10.0

    def engine_mode(self):
        """"internal" only when an engine can run here (installed, set by hand, or a
        build to download exists for this device); otherwise behave as external."""
        return self._mode_for(self.addon)

    @staticmethod
    def _mode_for(addon):
        mode = addon.getSetting("engine_mode") or "internal"
        if mode == "external" or not internal_usable(addon.getSetting("engine_path")):
            return "external"
        return "internal"

    def _engine_settings(self):
        return (self.engine_mode(), self.addon.getSetting("engine_path"),
                self.addon.getSetting("engine_port") or "8789", self.addon.getSetting("tmdb_token"),
                self.addon.getSetting("engine_mode") or "internal")

    def _source_signature(self):
        external = self.engine_mode() == "external"
        return (self._engine_settings(), self.addon.getSetting("frame_source"),
                self.addon.getSetting("backend_url").rstrip("/") if external else "",
                server_profiles.credential_for(self.addon) if external else "")

    def _mark_web_ui(self):
        """Web UI off: a bridge still serving a phone ends (web_service.serve, Neon gate #4)."""
        if HOME is None:
            return
        if self._web_ui:
            HOME.clearProperty("XRay.WebOff")
        else:
            HOME.setProperty("XRay.WebOff", "true")

    def settings_changed(self):
        self.addon = xbmcaddon.Addon()
        self.connection.changed(self.addon)
        web_ui, self._web_ui = self.addon.getSetting("web_ui") != "false", getattr(self, "_web_ui", True)
        if web_ui and not self._web_ui:
            from .first_run import native_setup_lock
            from .web_address import configured_endpoint
            if configured_endpoint(xbmc).state == "disabled":
                # The start page holds the lock while it has Settings open and warns itself.
                with native_setup_lock() as free:
                    if free:
                        xbmc.executebuiltin("RunScript(script.kodi.xray,web_server_warning)")
        self._web_ui = web_ui
        self._mark_web_ui()
        signature = self._source_signature()
        previous, self._source_settings = self._source_settings, signature
        limit = self._cache_mb("cache_server_mb")
        if signature[2:] != previous[2:]:
            self._server_limit_edited = False
        if limit != self._server_limit:
            self._server_limit, self._server_limit_edited = limit, True
        if signature == previous:
            return  # a panel preference must not wake a sleeping engine
        if self._playing or self.open_video is not None:
            self._end_playback()
            FILES.unshare()
        if signature[0] != previous[0]:
            self.start_engine()
        self.sync_file_server()
        if self._playing:
            if self._can_send():
                self.session_start()
            self._warm_video_file()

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
            if HOME is not None and not stopping():
                HOME.setProperty("XRay.EngineStartError", "Engine not available: see Settings")
            return False

    def _start_engine(self, force, quiet):
        self.addon = xbmcaddon.Addon()
        signature = self._engine_settings()
        previous = self.engine_signature
        if not force and signature == previous:
            return False
        unsupported = signature[0] == "external" and signature[-1] == "internal"
        if signature != previous:
            self._engine_reset()  # new engine settings: automatic restarts may try again
            if not unsupported:
                if self._later_engine and previous and previous[0] == "external" and previous[-1] == "internal":
                    HOME.clearProperty(NO_ENGINE_TOAST)  # the queued warning was never shown
                self._clear_engine_notice()
        self.engine_signature = signature
        # Any start in flight is replaced (its result is ignored by serial): every
        # return below without a new start must not leave "Engine starting…" behind.
        self.engine_live = self.engine_starting = False
        self.engine_wait_failed = False
        self._session_pending = self._session_ready = self._session_retried = False
        self.engine_message = None
        HOME.clearProperty("XRay.EngineStartError")
        # Only an attempt marker crosses the service/menu boundary, never the key.
        HOME.clearProperty("XRay.EngineModels")
        HOME.setProperty("XRay.EngineAttempt", repr(time.monotonic()))
        if self.engine_mode() != "internal":
            ENGINE.stop()
            if unsupported:
                self._no_engine_notice()
            return False
        HOME.clearProperty("XRay.EngineIdle")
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
                self.engine_message = "Internal engine not installed: open Kodi X-Ray to get it"
            elif "port" in error and "used by another program" in error:
                self.engine_message = "Internal engine port is in use: change Local engine port in Settings"
            else:
                self.engine_message = "Engine not available: see Settings"
            self._engine_failed(self.engine_message, quiet=quiet)
            return False
        self._clear_engine_notice()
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
        """Internal is selected but there is no engine for this device: said once per Kodi session,
        on the panel at the next X-Ray press."""
        if stopping() or HOME is None or HOME.getProperty(NO_ENGINE_TOAST) == "true":
            return
        HOME.setProperty(NO_ENGINE_TOAST, "true")
        self._tell("No Internal engine for this device. Choose External engine (your home server) "
                   "in Settings \u2192 Setup.", seconds=8.0, engine=True)

    def _clear_engine_notice(self):
        if self._later_engine:
            self._later_engine = None
            self.engine_notified = False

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
        if message is None and self.engine_failures >= 2:
            message = "Internal engine keeps stopping. Details: engine.log in the add-on data folder."
        if not message:
            return
        HOME.setProperty("XRay.EngineStartError", message)
        if quiet or self.engine_notified:
            return
        self.engine_notified = True
        self._tell(message, engine=True)

    def _can_send(self):
        """1.2.1: only send data once our own process has answered with its token."""
        if self.setup_required:
            return False
        return self.engine_mode() != "internal" or (
            self.engine_live and not self.engine_starting and not self.engine_wait_failed and ENGINE.running())

    def _engine_ready(self, ok):
        self.engine_starting = False
        self.engine_wait_failed = not ok
        retry, self.retry_pending = self.retry_pending and self.retry_generation == self.generation, False
        if not ok:
            message = "Internal engine didn\u2019t start. Details: engine.log in the add-on data folder."
            if not stopping():
                # A waiting X-Ray request always ends with this message, even
                # when the failure toast was already shown earlier in this run.
                self._engine_failed(message, quiet=retry)
                if retry:
                    self.engine_notified = True
                    self._problem(message)
            if retry:
                self._set_state("unavailable", active=False, count=0)
            return
        self._clear_engine_notice()
        HOME.clearProperty("XRay.EngineStartError")
        HOME.clearProperty("XRay.EngineIdle")
        HOME.clearProperty("XRay.EngineModels")
        self._note_engine_models()
        with self._video_lock:
            opened = self.open_video
            if opened and opened[0] == self.playback_generation and self.engine_mode() == "internal":
                self.open_video = (opened[0], opened[1], ENGINE.url, ENGINE.token)
                self.next_keep_alive = 0.0
        if active_video_player_id() is not None:
            self.engine_idle_at = None
            self.session_start()
        else:
            self.engine_idle_at = time.monotonic() + self.ENGINE_IDLE_STOP
        if retry and xbmc.getCondVisibility("Player.Paused"):
            # 1.2.1: reuse the original capture without hiding the dock again.
            if self._active_analysis() and "image" in (self.last_payload or {}):
                self._dispatch()
            else:
                self._request_scene()

    def _ask_new_engine(self, state):
        """An update replaced the engine during a press: the old one's answer never comes."""
        if state["last"] is not None:
            self._show(state["last"])
        elif self.engine_starting:
            self.retry_generation, self.retry_pending = self.generation, True
            self._progress = state["next_at"] = None  # the old engine's step
            self._time_stage("retry_wait")
            self._step("Restarting the Internal engine\u2026")
        else:
            self._set_state("unavailable", active=False, count=0)
            self._problem(self.engine_message or "Internal engine is not ready. Try again.")

    def _start_analysis_timing(self, generation, requested_at):
        self._analysis_requested = generation, requested_at
        self._analysis_timing = (_AnalysisTiming(generation, requested_at)
                                 if self._bool_setting("debug_logging", False) else None)

    def _current_timing(self):
        timing = self._analysis_timing
        return timing if timing and timing.generation == self.generation else None

    def _time_stage(self, stage):
        timing = self._current_timing()
        if timing and stage != timing.stage:
            timing.switch(stage, time.monotonic())

    def _active_analysis(self):
        state = self._analysing
        return (state and state.get("generation") == self.generation and not state.get("close_at")
                and state.get("phase") != "capture" and self.overlay is not None and not self.overlay.closed
                and not stopping() and xbmc.getCondVisibility("Player.Paused"))

    # -- the internal engine only while it is needed (owner, 2026-12-13) -------------------------
    # Kodi starts it once (its face models are checked), and it stops ENGINE_IDLE_STOP seconds
    # after the last playback ended; a playback starts it again. Idle Kodi holds no engine RAM.
    ENGINE_IDLE_STOP = 90.0

    def _note_engine_models(self):
        """What the start page says while the engine is stopped: its models were there."""
        from .home import _health

        serial, url = ENGINE.serial, ENGINE.url

        def work():
            health = _health(url)
            if (health is None and not MONITOR.waitForAbort(0.5)
                    and serial == ENGINE.serial and self.engine_live and not stopping()):
                health = _health(url)
            if health is not None:
                self.results.put(("engine_models", serial, health, None))

        self._thread(work, "kodi-xray-models")

    def _engine_idle_tick(self):
        if self.engine_idle_at is None or time.monotonic() < self.engine_idle_at:
            return
        if self.engine_mode() != "internal" or not (self.engine_live or ENGINE.running()):
            self.engine_idle_at = None
            return
        if self.engine_starting or self.overlay is not None or HOME.getProperty("XRay.Downloading") \
                or active_video_player_id() is not None:
            self.engine_idle_at = time.monotonic() + 30  # in use: looked at again later
            return
        self.engine_idle_at = None
        xbmc.log("Kodi X-Ray: nothing has played for {:.0f} s: stopping the face engine".format(
            self.ENGINE_IDLE_STOP), xbmc.LOGINFO)
        ENGINE.idle_stop()
        self.engine_live = self.engine_starting = False
        self.engine_signature = None  # the next playback starts it, with the settings of then
        HOME.setProperty("XRay.EngineIdle", "true")

    def _engine_for_playback(self):
        """A playback starts: the internal engine is started when it was stopped. True when the
        engine answers already (the session can start now; else _engine_ready starts it)."""
        self.engine_idle_at = None
        if self.engine_mode() != "internal":
            return True
        if self.engine_starting:
            return False
        if self._can_send():
            return True
        if self.engine_failures >= 2:
            self._engine_reset()  # a new playback: one more attempt
        self.start_engine(force=True, quiet=True)
        return False

    def _ping_engine(self):
        """Every 30 s: keeps an engine-v6 alive and notices a dead or replaced engine."""
        if not self.engine_live or self.engine_starting or self.engine_mode() != "internal" \
                or self.engine_failures >= 2:
            return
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
        # Automatic also defers the dock and skips speculative file warm-up.
        return self.settings()["frame_source"] != "file"

    @staticmethod
    def _live_tv():
        path = xbmc.getInfoLabel("Player.FilenameAndPath") or ""
        return path.lower().startswith("pvr://") or bool(xbmc.getInfoLabel("VideoPlayer.ChannelName"))

    SESSION_TIMEOUT_MIN = 30.0

    def session_start(self, request_media=None):
        recovery = request_media is not None
        if self._session_pending or self._session_ready or self._session_retried:
            return
        if stopping() or not self._can_send():
            return
        generation = self.playback_generation
        settings = self.settings()
        if self.engine_mode() == "external" and not (settings["backend_url"] and settings["api_token"]):
            return  # no server set up yet: nothing to warn about at every playback
        if self._live_tv():
            return  # Live TV has no cast to prepare
        # Never the file's path: it can hold a password or a stream token. In Video file mode
        # the engine gets the video from the add-on's file server instead.
        media = request_media if recovery else current_media(include_file=False)
        if not media:
            return
        payload = {
            "client_id": self.client_id,
            "kodi_version": kodi_version(),
            "platform": platform_name(),
            "media": {key: value for key, value in media.items() if key != "file"},
        }
        if generation != self.playback_generation:
            return
        self._session_pending = True
        self._session_retried = recovery
        # Local 2: a web episode's guest cast arrived after the old eight-second
        # cutoff. Keep the partial panel interactive while this request can answer.
        self._session_deadline = time.monotonic() + max(settings["timeout"], self.SESSION_TIMEOUT_MIN)
        self._spawn("session", generation, "/api/v1/session/start", payload)

    def _recover_session(self):
        # Neon #8: retry failed or skipped preparation once, alongside a real analysis.
        media = (self.last_payload or {}).get("media")
        if media:
            self.session_start(media)

    def pause(self, manual=False):
        if self.setup_required:
            return
        if self._suppress_pause and not manual:
            # Pause issued by the X-Ray key itself; the frame is already captured.
            self._suppress_pause = False
            return
        closing = self.overlay is not None
        self.close_overlay()
        if not manual and not self._bool_setting("auto_pause", False):
            return
        self._pause_wait = None
        self.generation += 1
        # As a press (Neon gate #6): what this closed can still be on screen, and the attempt log.
        self._capture_settle = self.generation if closing else None
        self._new_attempt(self.generation)
        debounce = 0 if manual else int(self.addon.getSetting("pause_debounce_ms") or 350)
        now = time.monotonic()
        self._start_analysis_timing(self.generation, now)
        self.due_at = now + debounce / 1000.0
        self._set_state("waiting", active=False, count=0)

    def resume(self):
        self._pause_wait = None
        self._press_again = self._seeked = False
        self._suppress_pause = False
        self.generation += 1
        self.due_at = None
        # The paused frame (10 MB of base64 for 1080p) is never asked again once playback goes on
        # (its generation is over): only the title stays, for person pages (review #22).
        if isinstance(self.last_payload, dict) and "image" in self.last_payload:
            self.last_payload = {key: value for key, value in self.last_payload.items() if key != "image"}
        self.close_overlay()
        self._set_state("idle", active=False, count=0)

    def seek(self):
        # Kodi tells about a seek late: after its key delay, or when the player has done it. An
        # X-Ray press can already be waiting by then. The seek only moved its picture: ask again
        # there, in the next service step (this callback runs inside the press's own waits).
        state = self._analysing or {}
        waiting = self._press_again or (  # a second seek before that step: still asked
            self._press == self.generation != self._finished_generation and not state.get("visible"))
        self.resume()
        self._seeked = True
        if waiting:
            self._press_again = True
        elif xbmc.getCondVisibility("Player.Paused"):
            self.pause()

    def _end_playback(self):
        # 1.2.1: Kodi can start the next episode without sending a stop first.
        self.playback_generation += 1
        forget_item()
        self._close_open_video()
        self._session_pending = self.retry_pending = self._suppress_pause = False
        self._session_ready = self._session_retried = False
        self.last_payload = {}
        self.return_watch = self._reopen = self._analysing = self._progress = None
        self.resume()

    def stop(self):
        self._playing = False
        self._end_playback()
        FILES.stop()
        if self.engine_mode() == "internal" and (self.engine_live or self.engine_starting):
            self.engine_idle_at = time.monotonic() + self.ENGINE_IDLE_STOP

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
        item = playing_item(player_id)
        path = item.get("file") or ""
        match = self.PLUGIN.match(path)
        if match:
            return match.group(1).lower()
        if path.lower().endswith(".strm"):
            # A .strm file always counts as an add-on: it names the add-on, or holds a
            # stream URL that some add-on wrote (even when it is in the library).
            try:
                handle = xbmcvfs.File(path)
                try:
                    match = self.PLUGIN.search(handle.read(2048))  # only its start: never a whole file
                finally:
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
        if self.setup_required:
            return
        self._playing = True
        self._end_playback()
        FILES.unshare()
        self.source = self.detect_source()
        self.return_watch = None
        xbmc.log("Kodi X-Ray: playing from {}".format(self.source), xbmc.LOGINFO)
        if self._engine_for_playback():
            self.session_start()
        self._warm_video_file()

    WARM_DELAY = 10.0  # s after the picture starts: Kodi's own buffering goes first

    def _warm_video_file(self):
        """Video file: the new video's start and end are read into the file server's memory
        in the background. FFmpeg reads the header and the index there before anything
        else, which cost the first X-Ray about 3 s on a 4K web stream (CB1, 2026-12-13)."""
        if self.screen_mode() or self._live_tv():
            return
        player_id = active_video_player_id()
        if player_id is None:
            return
        item = playing_item(player_id)
        path = item.get("file") or ""
        if not path:
            return
        generation = self.playback_generation
        epoch = FILES.epoch()

        def work():
            if MONITOR.waitForAbort(self.WARM_DELAY) or generation != self.playback_generation:
                return
            self.sync_file_server()
            if not FILES.running():
                return
            try:
                # Only while this playback is still the one (review: a stop between the check above
                # and the share must not serve the old video again).
                if FILES.share(path, epoch=epoch) is None:
                    return
                FILES.prefetch(path)
            except Exception as exc:  # only a head start: X-Ray reads it all itself anyway
                xbmc.log("Kodi X-Ray: video file not read ahead: {}".format(type(exc).__name__), xbmc.LOGDEBUG)
                return
            self._open_video_ahead(path, generation, epoch)

        self._thread(work, "xray-warm-file")

    OPEN_AHEAD_WAIT = 60.0  # s: how long the opening ahead waits for an internal engine still starting

    def _open_video_ahead(self, path, generation, epoch):
        """Engine 20: the engine opens the video now and keeps it open while it plays, so the
        first X-Ray press only winds it to the paused moment (on the warm-up thread)."""
        deadline = time.monotonic() + self.OPEN_AHEAD_WAIT
        while not self._can_send():
            if MONITOR.waitForAbort(1.0) or time.monotonic() > deadline or generation != self.playback_generation:
                return
        settings = self.settings()
        if not settings["backend_url"] or not settings["api_token"]:
            return
        try:
            kodi_ip = "127.0.0.1" if self.engine_mode() == "internal" else kodi_address(settings["backend_url"])
            shared = FILES.share(path, epoch=epoch)
            if shared is None or generation != self.playback_generation:
                return
            address, port = shared
            video_url = "http://{}:{}{}".format(kodi_ip, port, address)
            XRayApi(settings["backend_url"], settings["api_token"], 5).post(
                "/api/v1/video/open", {"video_url": video_url, "position": playback_position() or 0.0})
        except ApiError as exc:
            if exc.status not in (404, 405):  # an engine before 20 opens it at the first press
                xbmc.log("Kodi X-Ray: video not opened ahead: {}".format(exc), xbmc.LOGDEBUG)
            return
        except Exception as exc:
            xbmc.log("Kodi X-Ray: video not opened ahead: {!r}".format(exc), xbmc.LOGDEBUG)
            return
        self._remember_open_video(generation, video_url, settings)

    def _remember_open_video(self, generation, video_url, settings):
        opened = (generation, video_url, settings["backend_url"], settings["api_token"])
        with self._video_lock:
            if generation == self.playback_generation and (
                    self.engine_mode() != "internal" or opened[2:] == (ENGINE.url, ENGINE.token)):
                old, self.open_video = self.open_video, opened
            else:
                old = opened
                opened = None
        if old and old != opened:
            self._thread(lambda: self._send_close(*old[1:]), "kodi-xray-video-close")

    KEEP_ALIVE = 45.0

    def _keep_alive_tick(self):
        """While a video plays: a server started on demand (engine 20) stays up, and the video the
        engine keeps open is kept (it closes one nobody used for 10 minutes)."""
        now = time.monotonic()
        if now < self.__dict__.get("next_keep_alive", 0.0):
            return
        self.next_keep_alive = now + self.KEEP_ALIVE
        if active_video_player_id() is None:
            return
        opened = self.open_video
        if opened is not None and opened[0] == self.playback_generation:
            _generation, video_url, backend_url, token = opened
            if self.engine_mode() == "internal" and (backend_url, token) != (ENGINE.url, ENGINE.token):
                return
            path, payload = "/api/v1/video/open", {"video_url": video_url, "position": playback_position() or 0.0}
        elif self.engine_mode() != "internal":
            settings = self.settings()
            backend_url, token = settings["backend_url"], settings["api_token"]
            if not backend_url or not token:
                return
            path, payload = "/api/v1/ping", None
        else:
            return  # the internal engine: pinged every 30 s already

        owner = self._request_owner()

        def send():
            if owner != self._request_owner() or not self._can_send() or opened != self.open_video:
                return
            try:
                api = XRayApi(backend_url, token, 5)
                api.get(path) if payload is None else api.post(path, payload)
            except Exception:
                pass  # asleep or gone: the next press or playback wakes it
            finally:
                if payload is not None and opened != self.open_video:
                    self._send_close(video_url, backend_url, token)

        self._thread(send, "kodi-xray-keep-alive")

    def _close_open_video(self):
        with self._video_lock:
            opened, self.open_video = self.open_video, None
        if opened is not None:
            _generation, video_url, backend_url, token = opened
            self._thread(lambda: self._send_close(video_url, backend_url, token), "kodi-xray-video-close")

    def _send_close(self, video_url, backend_url, token):
        if backend_url == ENGINE.url and self.engine_mode() == "internal" and (
                token != ENGINE.token or not self._can_send()):
            return  # the previous process has already released this video
        try:
            XRayApi(backend_url, token, 3).post("/api/v1/video/close", {"video_url": video_url})
        except Exception:
            pass  # an engine that stopped or an older one: nothing is open there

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
        if not self._can_send():
            return None
        api = XRayApi(settings["backend_url"], settings["api_token"], min(settings["timeout"], INFO_TIMEOUT))
        query = {"name": name or ""}
        exclude = self._current_titles()
        if exclude:
            query["exclude"] = ",".join(exclude)
        path = "/api/v1/people/{}/info?{}".format(
            urllib.parse.quote(str(person_id or "-"), safe=":"), urllib.parse.urlencode(query))
        try:
            data = api.get(path)
            released = release_date() if data else None
            return dict(data, released=released[0], episode=released[1]) if released else data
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
                self._tell("{} isn’t in your library".format(title))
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
            self._reopen_soon(watch)
            return
        if not watch["seen"] and age > 20:
            # The person page never opened (add-on error, nothing found): back to the video.
            self.return_watch = None
            if not xbmc.getCondVisibility("Window.IsActive(fullscreenvideo)"):
                xbmc.executebuiltin("ActivateWindow(fullscreenvideo)")
            self._reopen_soon(watch)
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
            self._reopen_soon(watch)

    _pause_wait = None  # (generation, until when): a press waits for Kodi to pause
    _reopen = None
    REOPEN_WAIT = 10.0  # from the way back on, however long the page was open

    def _reopen_soon(self, watch):
        panel = watch.get("panel")
        self._reopen = dict(panel, at=time.monotonic()) if panel else None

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

    PHOTOS_EVERY, LEGACY_EVERY, PHOTOS_GIVE_UP = 0.5, 3.0, 120.0
    # Form 1: a whole response is already one batch. Only group across responses
    # if credits can trigger another match before the next gallery poll.
    GROUP_SECONDS = 0.2
    MAX_MATCHES = 3  # first answer, optional intermediate batch and a final pass

    def _settings_action_tick(self):
        """Settings opened from Kodi's add-on screen: nothing else waits for it, so the service runs
        Manage servers or Test connection. When the start page opened Settings it holds the native
        lock and runs them itself."""
        action = HOME.getProperty("XRay.SettingsAction")
        if not action:
            return
        from .first_run import native_setup_lock

        with native_setup_lock() as free:
            if free and HOME.getProperty("XRay.SettingsAction") == action:
                HOME.clearProperty("XRay.SettingsAction")
                if action in ("manage_servers", "test_connection"):
                    xbmc.executebuiltin("RunScript(script.kodi.xray,settings_action,{})".format(action))

    def tick(self):
        self._settings_action_tick()
        if HOME.getProperty("XRay.WebStart"):
            HOME.clearProperty("XRay.WebStart")
            if getattr(self, "_web_ui", True) and not getattr(self, "_web_active", False):
                self._web_active = True

                def bridge():
                    try:
                        from .web_service import serve
                        serve(HOME)
                    finally:
                        self._web_active = False

                self._thread(bridge, "kodi-xray-web")
        if self.setup_required and HOME.getProperty("XRay.SetupChanged"):
            from .first_run import apply_defaults
            from .setup_profile import Stage

            HOME.clearProperty("XRay.SetupChanged")
            # An inter-interpreter signal is not proof that setup completed.
            self.setup_required = apply_defaults().stage != Stage.COMPLETE
            if not self.setup_required and active_video_player_id() is not None:
                self.playback_started()
        self._sync_panel_keys()
        if self._reload_keys_at and time.monotonic() >= self._reload_keys_at:
            # Once more, a while after the start: a reload asked for while Kodi was installing
            # this add-on's update was not carried out (CB1, 1.0.6.1), and Kodi kept the old keys.
            self._reload_keys_at = None
            xbmc.executebuiltin("Action(reloadkeymaps)")
        self._track_browsing()
        self._watch_return()
        self._reopen_tick()
        if HOME.getProperty("XRay.RestartEngine") == "true":
            # 1.3.1 (CB1 first use): retire the old build's warning before a dock can open.
            defer = (HOME.getProperty("XRay.EngineIdle") == "true"
                     and HOME.getProperty("XRay.EngineModels") == "ok"
                     and not HOME.getProperty("XRay.EngineStartError")
                     and not self.engine_starting and active_video_player_id() is None)
            self._clear_engine_notice()
            self._engine_reset()
            HOME.clearProperty("XRay.EngineStartError")
            if not defer:
                HOME.clearProperty("XRay.EngineIdle")
                HOME.clearProperty("XRay.EngineModels")
            HOME.clearProperty("XRay.RestartEngine")
            if defer:
                self.engine_signature = None  # a healthy idle engine stays asleep through updates
            else:
                waiting = self._analysing if self.engine_mode() == "internal" and self._active_analysis() else None
                self.start_engine(force=True)  # verify the replacement, including its models
                if waiting:
                    self._ask_new_engine(waiting)
        # 1.3.2: a queued session failure or reply can still change this wait.
        wait = self._analysing
        drain_first = (wait and wait.get("phase") in ("credits", "legacy")
                       and self._session_pending and not self.results.empty())
        if not drain_first:
            self._analysing_tick()
        if self.overlay is not None and hasattr(self.overlay, "animate"):
            self.overlay.animate()  # a notice on the panel goes after its time
        FILES.tidy()  # a kept video handle nobody asked for in a minute is closed
        if HOME.getProperty("XRay.Maintenance"):
            self._maintenance(HOME.getProperty("XRay.Maintenance"))
        self._engine_update_tick()
        self._engine_idle_tick()
        self._keep_alive_tick()
        if not self.setup_required:
            self._cache_sync_tick()
        self.connection.tick(self)
        again, self._press_again = self._press_again, False
        if HOME.getProperty("XRay.Manual") == "true":
            HOME.clearProperty("XRay.Manual")
            again = again or not self._just_resumed()
        if again:
            self.manual_trigger()
        self._ping_engine()
        if self.overlay and not (self._pause_wait and self._pause_wait[0] == self.generation):
            # (Video file's dock is up before Kodi has paused: _pause_ready keeps or closes it)
            if self._adapter is None:
                self._adapter = load_adapter()
            if not xbmc.getCondVisibility(self._adapter.visibility_condition()):
                self.close_overlay()
        if self.due_at is not None and time.monotonic() >= self.due_at:
            self.due_at = None
            if self._pause_ready():
                self._request_scene()
        while True:
            try:
                kind, generation, result, error, *metadata = self.results.get_nowait()
            except queue.Empty:
                break
            if kind == "connection":
                self.connection.finish(generation, result)
                continue
            owner = metadata[0] if metadata else None
            if owner and owner != self._request_owner():
                continue
            if kind in ("engine", "engine_models", "ping") and (
                    generation != ENGINE.serial or self.engine_mode() != "internal"):
                continue  # from a replaced start, or Internal is no longer selected
            if kind == "engine":
                self._engine_ready(result)
                continue
            if kind == "engine_models":
                if self.engine_live:
                    HOME.setProperty("XRay.EngineModels", "ok" if result else "missing")
                continue
            if kind == "ping":
                if result == "ok":
                    self._engine_reset()
                    if self.engine_wait_failed:
                        self._engine_ready(True)  # a late start needs the session or an idle deadline
                elif result == "busy" or HOME.getProperty("XRay.Downloading"):
                    # Answered too slowly: busy analysing, not gone. Downloading: on Windows the update
                    # ends the engine on purpose to swap it (still asked, or it stops as idle mid-film).
                    pass
                else:
                    # A successful restart invalidates the old reply. Resolve the
                    # waiting press even if the health check noticed the loss first.
                    waiting = self._active_analysis()
                    if waiting and self._analysing["last"] is not None:
                        self._show(self._analysing["last"])
                        waiting = False
                    self._engine_failed()
                    restarted = self._restart_engine("not answering ({})".format(result))
                    if waiting and restarted and self.retry_generation != self.generation:
                        self.retry_generation, self.retry_pending = self.generation, True
                        self._time_stage("retry_wait")
                        self._step("Restarting the Internal engine…")
                    elif waiting and (restarted is not None or self.engine_failures >= 2):
                        self._set_state("unavailable", active=False, count=0)
                        self._problem(self.engine_message or "Internal engine is not ready. Try again.")
                continue
            if kind == "session":
                if generation != self.playback_generation:
                    continue  # about an earlier playback
                pending, self._session_pending = self._session_pending, False
                if owner and owner[1] == "external":
                    self._record_external_engine(owner[2], result, error)
                if error:
                    xbmc.log("Kodi X-Ray: session start failed: {}".format(error), xbmc.LOGWARNING)
                    if not self.session_warned and not stopping():
                        self.session_warned = True  # once per outage
                        self._tell(self._error_message(error, "Face recognition unavailable"))
                    if pending and self._active_analysis():
                        # The press may have beaten this failure to the service loop.
                        self._recover_session()
                        state = self._analysing
                        if self._session_pending and state and state["phase"] in ("credits", "legacy"):
                            # Only the single recovery request can extend the wait.
                            state["next_at"] = self._session_deadline
                else:
                    self._session_ready = True
                    self.session_warned = False
                    HOME.setProperty("XRay.Ready", "true")
                    self._remember_media(generation, result or {})
                    self._late_crew()
                if pending and not self._session_pending:
                    self._credits_arrived(None if error else result)
                continue
            if kind == "gallery":
                self._gallery_answer(generation, result, error)
                continue
            if generation != self.generation or generation == self._finished_generation \
                    or stopping() or not xbmc.getCondVisibility("Player.Paused"):
                continue
            state = self._analysing
            if state and state["phase"] != "match":
                continue  # a duplicate callback while waiting for the gallery
            timing = self._current_timing()
            if timing and len(metadata) > 1:
                timing.add_match(**metadata[1])
            self._progress = None  # this request has ended, including portrait work
            if error:
                if getattr(error, "status", None) in (404, 422, 502) and (self.last_payload or {}).get("video_url"):
                    # A failed read must not reopen on the next keep-alive.
                    with self._video_lock:
                        if self.open_video and self.open_video[:2] == (
                                self.playback_generation, self.last_payload["video_url"]):
                            self.open_video = None
                xbmc.log("Kodi X-Ray: request failed: {}".format(error), xbmc.LOGWARNING)
                if state and state["last"] is not None:
                    self._show(state["last"])
                    continue
                restarted = None
                if self.engine_mode() == "internal" and self.retry_generation != self.generation \
                        and self._engine_lost(error):
                    if self.engine_starting:
                        # Pressed while the engine is still starting (Kodi just
                        # started, or a restart): wait for it, _engine_ready repeats
                        # the request (or ends it with the real failure).
                        self.retry_generation = self.generation
                        self.retry_pending = True
                        self._time_stage("retry_wait")
                        self._step("Starting the Internal engine\u2026")
                        continue
                    restarted = self._restart_engine("failed a request", quiet=True)
                if restarted:
                    # One retry on a fresh engine instead of "Face analysis failed",
                    # and only one per X-Ray request.
                    self.retry_generation = self.generation
                    self.retry_pending = True
                    self._time_stage("retry_wait")
                    self._step("Restarting the Internal engine\u2026")
                    continue
                self._set_state("unavailable", active=False, count=0)
                if restarted is None:
                    self._problem(self._error_message(error, "Face analysis failed"))
                else:
                    self._problem(self.engine_message or "Engine not available: see Settings")
                continue
            # The panel itself says who was found.
            if not self._active_analysis():
                continue
            self.session_warned = False
            last = state["last"]
            if last is not None and not self._same_picture(last, result):
                self._show(last)
                continue
            # A repeated row is not a second face. Keep different boxes even
            # for one actor, as well as different actors sharing a name.
            people = []
            for person in result.get("people", []):
                if person not in people:
                    people.append(person)
            result["people"] = people
            self._took()
            state["unknown"] = pending_faces(result, "unknown_boxes")
            if self._waiting_for_credits(result):
                continue
            self._remember_media(self.playback_generation, result, session=False)
            if result.get("gallery_queued") and self._photos_missing(result):
                continue
            self._show(result)

        if drain_first and self._analysing is wait:
            self._analysing_tick()

        # Drain replies first. An answer that arrived at 180 ms can already
        # be queued when the 40 ms service tick crosses the 200 ms deadline.
        state = self._analysing
        if state and "reveal_at" in state and self._active_analysis():
            self._partial(state)
        if state and state.get("visible") and state["generation"] == self.generation and self.overlay is not None:
            self.overlay.set_partial_progress(self._partial_fraction(state))
        if state and state is self._analysing and state["generation"] == self.generation:
            self._pending_tick(state)

    @staticmethod
    def _same_picture(last, result):
        return (isinstance(result, dict) and isinstance(result.get("people"), list)
                and all(last.get(k) is None or result.get(k) == last[k] for k in ("media_key", "timestamp", "source")))

    def _pending_tick(self, state):
        """Consume worker snapshots only after draining results. A fast answer
        goes straight to the panel, never through an artificial scanning step."""
        window = self.overlay
        if window is None or not hasattr(window, "motion") or window.closed or stopping():
            return
        if "reveal_at" in state and not state.get("close_at") and not self.retry_pending:
            return  # keep any current sweep steady during the short grouping window
        progress = self._progress
        pending = state.get("unknown")
        if state["phase"] == "match" and progress and progress["generation"] == self.generation \
                and progress.get("id") and progress["id"] == state.get("progress_id"):
            pending = progress.get("pending") or pending
            portraits = progress.get("portrait_faces")
            if portraits and time.monotonic() - portraits[0] >= 0.08:
                pending = portraits[1]
        if state.get("close_at") or self.retry_pending:
            pending = None
        window.motion.replace(window, pending)

    def _record_external_engine(self, url, result, error):
        if error:
            if getattr(error, "status", None) in (401, 403):
                external_engine.remember(url, connection="token")
            elif getattr(error, "kind", None) in ("refused", "unreachable"):
                external_engine.remember(url, connection="unavailable")
            return
        record = external_engine.remember(url, (result or {}).get("external_engine"))
        if self._external_offer_checking or not external_engine.refresh_needed(record):
            return
        self._external_offer_checking = True

        def work():
            try:
                external_engine.refresh_offers(record["distribution"])
            finally:
                self._external_offer_checking = False

        self._thread(work, "kodi-xray-external-updates")

    # -- automatic engine update ---------------------------------------------------
    ENGINE_CHECK_FIRST, ENGINE_CHECK_EVERY = 120.0, 24 * 3600.0

    def _engine_update_tick(self):
        """Settings > Update face engine automatically (on by default): 2 minutes after the service
        starts (so also after an add-on update) and then once a day, a newer engine build is
        fetched in the background while nothing plays, and the engine restarts once nothing plays."""
        now = time.monotonic()
        state = self.__dict__.setdefault("_engine_update", {"next": now + self.ENGINE_CHECK_FIRST,
                                                             "thread": None, "ready": None})
        # The flag is set and cleared here, on the service's thread (review #9): the download
        # thread may still be in a network read when the service stops and lets go of HOME.
        if state.get("flagged") and not (state["thread"] is not None and state["thread"].is_alive()):
            state["flagged"] = False
            if state.get("result") != "busy":  # busy: Settings' download owns the flag (review #8)
                HOME.clearProperty("XRay.Downloading")
        # Kodi is asked what plays only when there is something to decide (review #23): never on
        # each of the ten idle ticks a second.
        if state["ready"] and self.overlay is None and active_video_player_id() is None:
            tag, state["ready"] = state["ready"], None
            HOME.setProperty("XRay.RestartEngine", "true")
            xbmc.log("Kodi X-Ray: face engine updated ({}): restarting it".format(tag), xbmc.LOGINFO)
        if now < state["next"] or (state["thread"] is not None and state["thread"].is_alive()):
            return
        state["next"] = now + self.ENGINE_CHECK_EVERY
        playing = self.overlay is None and active_video_player_id() is not None
        if (playing or self.overlay is not None or not self._bool_setting("auto_update_engine", True)
                or self.engine_mode() != "internal" or not installed_version()
                or HOME.getProperty("XRay.Downloading")):
            if playing or self.overlay is not None:
                state["next"] = now + 600  # busy: try again in 10 minutes
            return

        def idle_for_swap():
            """Windows ends the running engine to swap its folder: never while a video plays."""
            while active_video_player_id() is not None:
                if MONITOR.waitForAbort(10.0):
                    return False
            return not MONITOR.abortRequested()

        def work():
            monitor = MONITOR
            try:
                result, message = download_engine(lambda _percent: monitor.abortRequested(),
                                                  before_swap=idle_for_swap)
            except Exception as exc:
                result, message = "error", repr(exc)
            state["result"] = result
            self.workers.discard(threading.current_thread())
            xbmc.log("Kodi X-Ray: automatic engine update: {} ({})".format(result, message), xbmc.LOGINFO)
            if result == "installed":
                state["ready"] = installed_version() or "new build"

        HOME.setProperty("XRay.Downloading", "true")
        state["flagged"], state["result"] = True, None
        state["thread"] = threading.Thread(target=work, name="xray-engine-update", daemon=True)
        self.workers.add(state["thread"])  # stopping waits for it within its budget (STOP ends the download)
        state["thread"].start()

    def _maintenance(self, action):
        """Settings / start page asked to clear saved data or remove the engine: stop the engine
        first (its files and database are in use), delete, start again when there is still one."""
        from . import maintenance

        HOME.clearProperty("XRay.Maintenance")
        if action not in maintenance.ACTIONS:
            return
        self.close_overlay()
        try:
            ENGINE.stop(wait=2)
        except Exception:
            pass
        if action == "remove_engine":
            self.engine_live = self.engine_starting = self.engine_wait_failed = False
            self.engine_idle_at = self.engine_message = None
            self.retry_pending = False
            self._clear_engine_notice()
            self._engine_reset()
            for prop in ("XRay.EngineStartError", "XRay.EngineIdle", "XRay.EngineModels"):
                HOME.clearProperty(prop)
        try:
            left = maintenance.perform(action)
        except Exception as exc:  # the menu must hear an answer, never a silent success
            left = [repr(exc)]
        self.__dict__.pop("_cast_cache", None)
        self.engine_signature = None
        if left:
            xbmc.log("Kodi X-Ray: maintenance {} left {}".format(action, left), xbmc.LOGWARNING)
        else:
            xbmc.log("Kodi X-Ray: maintenance {} done".format(action), xbmc.LOGINFO)
        if action == "clear_data" and self.engine_mode() == "internal":
            self.start_engine(force=True, quiet=True)
        HOME.setProperty(maintenance.DONE, action + (maintenance.FAILED if left else ""))

    # -- the dock from the X-Ray press until the answer (owner, 2026-12-12) ---------------------
    # One panel: it opens the moment X-Ray is pressed (the crew from the session start already
    # in it), shows the real step and one bar, and the answer grows into it. Cast photos still
    # coming first: "1/2 Getting cast photos", then the same bar again for "2/2 Matching faces".
    EXPECTED = {"/api/v1/xray/frame": 3.0, "/api/v1/xray/video": 8.0}  # seconds, until measured here
    PROBLEM_SHOWN, ADVICE_SHOWN = 4.0, 10.0  # a problem on the panel closes it by itself after this long

    def _remember_media(self, generation, result, session=True):
        """What the engine said about the title playing: its crew and cast list (shown from the
        press on), and how many cast photos it is still fetching."""
        if generation != self.playback_generation or not isinstance(result, dict):
            return
        info = getattr(self, "media_info", None)
        if session or not info or any(key in result and result[key] != info.get(field) for key, field in (
                ("media_key", "media_key"), ("cast_scope", "cast_scope"), ("gallery_ready", "ready"))):
            self.__dict__.pop("_cast_cache", None)
            if getattr(self, "overlay", None) is not None:
                self.overlay._cast_stale = True
        if session or info is None or info.get("generation") != generation:
            info = self.media_info = {"generation": generation, "gallery": False, "crew": None,
                                      "cast_scope": None, "media_key": None}
        if session:
            info["gallery"] = "crew" in result  # engine-v15: crew in the answer, /media/{key}/gallery
        if "crew" in result:
            info["crew"] = list(result.get("crew") or [])
        if "cast_scope" in result:
            info["cast_scope"] = result.get("cast_scope")
        info["media_key"] = result.get("media_key") or info.get("media_key")
        info["ready"] = int(result.get("gallery_ready") or 0)
        info["queued"] = int(result.get("gallery_queued") or 0)

    def _media_now(self):
        info = getattr(self, "media_info", None)
        return info if info and info.get("generation") == self.playback_generation else None

    def _open_analysing(self, endpoint):
        """Show the loading dock after Screen capture or while Video file is being read."""
        self._begin_analysing(endpoint)
        self._show_analysing(endpoint)

    def _begin_analysing(self, endpoint):
        """The press's analysis state, without the dock (Screen capture opens it after its request)."""
        now = time.monotonic()
        generation = self.generation
        request = self._analysis_requested
        requested_at = request[1] if request and request[0] == generation else now
        expected = self.__dict__.setdefault("_expected", dict(self.EXPECTED)).get(endpoint, 5.0)
        self._analysing = {"started": now, "requested_at": requested_at, "endpoint": endpoint, "expected": expected,
                           "generation": generation, "close_at": None, "steps": 1, "phase": "capture",
                           "last": None, "next_at": None, "shown": 0.0}
        self._progress = None
        if self._analysing_overlay() is None:
            self.close_overlay()  # anything else on screen goes now, before a request is sent

    def _show_analysing(self, endpoint):
        if self._analysing_overlay() is not None:
            return  # the same press again (engine restarted): the dock stays
        self.close_overlay()
        if stopping():
            return
        generation = self.generation
        self._adapter = load_adapter()
        settings = self.settings()
        info = self._media_now() or {}
        crew = list(info.get("crew") or []) if settings.get("show_crew", True) else []
        text = "Reading frame from video file…" if endpoint.endswith("/video") else "Capturing picture…"
        self._last_step = text
        self.overlay = create_overlay({"analysing": {"text": text, "progress": 0.0}, "people": [], "crew": crew,
                                       "cast_scope": info.get("cast_scope")}, self._adapter, settings)
        self.overlay.show()
        self.overlay.activate(self.open_person, self._overlay_closed)
        self.overlay.on_show_now = lambda: self._show_now(generation)
        xbmc.log("Kodi X-Ray: analysing dock ({}, {} crew)".format(endpoint, len(crew)), xbmc.LOGINFO)
        if self._later_engine:
            later, self._later_engine = self._later_engine, None
        else:
            later, self._later = self._later, None
        if later and hasattr(self.overlay, "notice"):
            self.overlay.notice(later, 6.0)  # said while nothing was on screen

    def _late_crew(self):
        """The session answer came while the dock was already open: its crew goes in now, not
        with the answer (that moved everything once the cards came)."""
        overlay = self._analysing_overlay()
        info = self._media_now()
        if overlay is None or not info or not hasattr(overlay, "set_crew") \
                or not self.settings().get("show_crew", True):
            return
        if overlay.set_crew(list(info.get("crew") or [])):
            xbmc.log("Kodi X-Ray: crew into the open dock ({})".format(len(info.get("crew") or [])),
                     xbmc.LOGINFO)

    def _analysing_overlay(self):
        overlay = self.overlay
        if overlay is not None and getattr(overlay, "view", None) == "analysing" and not overlay.closed:
            return overlay
        return None

    def _dispatch(self):
        """The picture is ready: the missing cast photos first when the engine still fetches some,
        then the faces."""
        self._recover_session()
        info = self._media_now()
        state = getattr(self, "_analysing", None)
        if state is not None and info and info.get("gallery") and info.get("queued") and info.get("media_key"):
            state["phase"] = "check"  # one quick look: maybe they are in by now
            self._ask_gallery()
            return
        self._match()

    def _ask_gallery(self):
        self._time_stage("gallery_wait")
        info = self._media_now() or {}
        path = "/api/v1/media/{}/gallery".format(urllib.parse.quote(info.get("media_key") or "", safe=""))
        self._spawn("gallery", self.generation, path, None)

    def _gallery_answer(self, generation, result, error):
        state = getattr(self, "_analysing", None)
        if generation != self.generation or not self._active_analysis() or state["phase"] not in ("check", "photos"):
            return
        if error or not isinstance(result, dict):
            xbmc.log("Kodi X-Ray: cast photo count unavailable: {}".format(error), xbmc.LOGINFO)
            if state["last"] is not None:
                self._show(state["last"])
            else:
                self._match()
            return
        ready, queued = int(result.get("gallery_ready") or 0), int(result.get("gallery_queued") or 0)
        info = self._media_now()
        if info:
            info.update(ready=ready, queued=queued)
        now = time.monotonic()
        # Form 1: one slow photo can block an otherwise useful batch. Allow
        # one intermediate pass on growth, pacing Video file more conservatively
        # because each match may decode the same exact frame again.
        last = state["last"]
        if last is None and ready:
            self._match()
            return
        if queued <= 0 or now - state.get("photos_at", now) > self.PHOTOS_GIVE_UP:
            if last is not None and ready <= int(last.get("gallery_ready") or 0):
                self._show(last)
            else:
                self._match()
            return
        delay = 5.0 if state["endpoint"].endswith("/video") else 2.0
        if last is not None and state["requests"] == 1 and ready > int(last.get("gallery_ready") or 0) \
                and now - state["answered_at"] >= delay and (not last.get("people") or self._needs_matches(last)):
            self._match()
            return
        if state["phase"] != "photos":
            state.setdefault("photos_at", now)
            state.update(phase="photos", steps=2, shown=0.0)
        ready, total = self._photo_count(state, ready, queued)
        state["next_at"] = now + self.PHOTOS_EVERY
        self._step("1/2 Getting cast photos · {} of {}".format(ready, total))

    @staticmethod
    def _photo_count(state, ready, queued):
        """Ready and total for the dock, neither going back: a photo the engine retries is
        counted again for a moment (30 of 42, 30 of 41 on CB1, 2026-12-12)."""
        before = state.get("photos") or (0, 0)
        ready = max(ready, before[0])
        total = max(ready, ready + queued if not before[1] else min(before[1], max(ready, ready + queued)))
        state["photos"] = (ready, total)
        return ready, total

    def _match(self):
        """Step 2 (or the only step): the faces."""
        state = getattr(self, "_analysing", None)
        if state is None:
            return
        self._time_stage("match")
        state.update(phase="match", started=time.monotonic(), next_at=None, shown=0.0)
        state["requests"] = state.get("requests", 0) + 1
        self._progress = None  # nothing of the request before
        overlay = self._analysing_overlay()
        if state["steps"] == 2:  # the engine starts again from the picture
            self._step("2/2 " + ("Reading frame from video file…" if state["endpoint"].endswith("/video")
                                 else "Reading picture…"))
            if overlay is not None:
                overlay.set_progress(0.0)  # the same bar, from the start again
        self._spawn("xray", self.generation, self.last_endpoint or "/api/v1/xray/frame", self.last_payload)

    def _credits_arrived(self, session):
        state = getattr(self, "_analysing", None)
        if not self._active_analysis():
            return
        if state["phase"] == "credits":
            self._after_credits(state, session)
        elif state["phase"] == "legacy" and session and "crew" in session \
                and session.get("media_key") == state["last"].get("media_key"):
            # A press can beat session/start. We now know /gallery is available.
            state["next_at"] = None
            state["phase"] = "check"
            self._ask_gallery()
        elif state["phase"] == "legacy":
            if state.get("next_at") is not None:
                state["next_at"] = min(state["next_at"], time.monotonic() + self.LEGACY_EVERY)
            self._time_stage("retry_wait")
        elif state["phase"] == "match" and session:
            state["late_credits"] = session

    def _credits_deadline(self, now):
        # The deadline belongs to playback, not to each successive match.
        # Retain the short fallback for missing session timing and old engines.
        pending_until = getattr(self, "_session_deadline", 0.0) if self._session_pending else 0.0
        return max(now + 8.0, pending_until)

    def _waiting_for_credits(self, result):
        # 1.2.1 (CB1): an early answer can precede the guest cast itself. Zero
        # queued photos then says nothing about the faces still unidentified.
        state = self._analysing
        late = state.pop("late_credits", None)
        if result.get("gallery_queued") or not self._needs_matches(result):
            return False
        if not (self._session_pending or late) or state.get("checked_credits") or state["requests"] >= self.MAX_MATCHES:
            return False
        state.update(phase="credits", last=result, checked_credits=True, next_at=self._credits_deadline(time.monotonic()))
        self._time_stage("credits_wait")
        self._partial(state, imminent=True)
        if late:
            self._after_credits(state, late)
        else:
            self._step("Getting cast photos…")
            overlay = self._analysing_overlay()
            if hasattr(overlay, "set_show_now"):
                overlay.set_show_now(True)
        return True

    def _after_credits(self, state, session):
        result = state["last"]
        state["next_at"] = None
        if (session and session.get("media_key") == result.get("media_key")
                and (session.get("gallery_queued") or
                     int(session.get("gallery_ready") or 0) > int(result.get("gallery_ready") or 0))):
            self._dispatch()  # same paused picture, once, after the new cast photos
        else:
            self._show(result)

    @staticmethod
    def _needs_matches(result):
        return (result.get("retry_with_gallery") or result.get("unknown_faces") or result.get("unknown_boxes")
                or any(p.get("accepted") is not True for p in result.get("people", [])))

    def _partial(self, state, imminent=False):
        """Keep the latest whole snapshot, including corrections and removals.
        A short wait for a racing credits reply never restarts on another arrival."""
        if not state["last"].get("people") and not state.get("visible"):
            state.pop("reveal_at", None)
            return  # the loading dock still offers Show Now
        now = time.monotonic()
        if imminent:
            state.setdefault("reveal_at", now + self.GROUP_SECONDS)
        if now >= state.get("reveal_at", now):
            state.pop("reveal_at", None)
            self._show(state["last"], partial=True)

    def _photos_missing(self, result):
        """An answer while cast photos are still coming. True while X-Ray waits for them (the
        answer stays ready for OK: Show Now); False to show it now."""
        state = getattr(self, "_analysing", None)
        overlay = self._analysing_overlay()
        if state["requests"] >= self.MAX_MATCHES:
            return False
        # Old engines without explicit face counts still get a chance to fill gaps.
        if "unknown_faces" in result and not self._needs_matches(result):
            return False
        now = time.monotonic()
        state["last"] = result
        state.setdefault("photos_at", now)
        if now - state["photos_at"] > self.PHOTOS_GIVE_UP:
            return False
        ready, queued = int(result.get("gallery_ready") or 0), int(result.get("gallery_queued") or 0)
        info = self._media_now()
        if info and info.get("gallery") and info.get("media_key"):
            state.update(phase="photos", steps=2, shown=0.0, next_at=now + self.PHOTOS_EVERY)
            self._time_stage("gallery_wait")
            self._step("1/2 Getting cast photos · {} of {}".format(*self._photo_count(state, ready, queued)))
        else:  # before v15, or session/start has not yet advertised gallery support
            # Leave room for guest credits instead of spending both retries
            # on the same incomplete list while session/start is in flight.
            deadline = self._credits_deadline(now) if self._session_pending else now + self.LEGACY_EVERY
            state.update(phase="legacy", shown=0.0, next_at=deadline)
            self._time_stage("credits_wait" if self._session_pending else "retry_wait")
            self._step("Getting cast photos · {} of {}".format(*self._photo_count(state, ready, queued)))
        if hasattr(overlay, "set_show_now"):
            overlay.set_show_now(True)
        self._partial(state)
        return True

    def _show_now(self, generation):
        """OK while the cast photos are still coming: what there is."""
        state = getattr(self, "_analysing", None)
        if generation == self.generation and self._active_analysis() and state.get("last") is not None:
            xbmc.log("Kodi X-Ray: Show Now", xbmc.LOGINFO)
            self._show(state["last"])

    def _step(self, text):
        """A new step while X-Ray works: the dock's status line."""
        overlay = self._analysing_overlay()
        if overlay is not None and hasattr(overlay, "set_status"):
            overlay.set_status(text)
        if text != getattr(self, "_last_step", None):
            self._last_step = text
            xbmc.log("Kodi X-Ray: dock: {}".format(text), xbmc.LOGINFO)

    def _problem(self, message, advice=None):
        """What went wrong, in the dock the user is looking at; otherwise said at the next press."""
        self._press = None  # answered: a later seek does not ask again
        overlay = self._analysing_overlay()
        if overlay and hasattr(overlay, "motion") and not stopping():
            overlay.motion.replace(overlay, None)
        if overlay is not None and overlay.show_problem(message, advice):
            self._told(message)
            xbmc.log("Kodi X-Ray: dock problem: {}{}".format(message, " | " + advice if advice else ""),
                     xbmc.LOGINFO)  # for support
            state = getattr(self, "_analysing", None)
            if state is not None:
                long = advice or len(message) > 60
                state["close_at"] = time.monotonic() + (self.ADVICE_SHOWN if long else self.PROBLEM_SHOWN)
                state["next_at"] = None
            return
        self._tell("{}. {}".format(message, advice) if advice else message)

    def _took(self):
        """An answer came: remember how long the faces took (the next bar fills in about that time)."""
        state = getattr(self, "_analysing", None)
        if not state or state.get("generation") != self.generation or state.get("close_at") \
                or state.get("phase") != "match":
            return
        state["answered_at"] = time.monotonic()
        took = state["answered_at"] - state["started"]
        expected = self.__dict__.setdefault("_expected", dict(self.EXPECTED))
        old = expected.get(state["endpoint"], took)
        expected[state["endpoint"]] = min(60.0, max(0.5, old * 0.5 + took * 0.5))

    def _analysing_tick(self):
        """Every service step (40 ms while the panel is up): the bar, the step, the next look."""
        state = getattr(self, "_analysing", None)
        overlay = self._analysing_overlay()
        if not state:
            return
        now = time.monotonic()
        if state.get("close_at"):
            if now >= state["close_at"]:
                self._analysing = None
                self.close_overlay()
            return
        if not self._active_analysis():
            return
        if state.get("next_at") is not None and now >= state["next_at"]:
            state["next_at"] = None  # until this answer is back
            if state["phase"] == "credits":
                self._show(state["last"])
                return
            if state["phase"] == "photos":
                self._ask_gallery()
            elif state["phase"] == "legacy":
                self._match()
        if overlay is None:
            return
        if state["phase"] in ("photos", "legacy") and state.get("photos"):
            ready, total = state["photos"]
            fraction = max(state.get("shown", 0.0), ready / float(max(1, total)))
            state["shown"] = fraction
        elif state["phase"] == "match":
            fraction = self._bar_fraction(state, now)
            text = self._match_text(state)
            if text:
                self._step(text)
        else:
            return
        overlay.set_progress(fraction)

    def _bar_fraction(self, state, now):
        """The engine's work is the first 90% of the bar, the cast photos the rest. With an
        engine that reports its steps the bar is at its real step and moves on towards the end
        of that step while it lasts; otherwise it goes by how long answers took before."""
        progress = getattr(self, "_progress", None)
        if progress is None or progress.get("generation") != state.get("generation"):
            progress = {}
        if progress.get("portraits"):
            got, total = progress["portraits"]
            fraction = 0.9 + 0.1 * got / max(1, total)
        elif progress.get("engine"):
            start, end, at = progress["engine"]
            span = max(0.0, end - start)
            settle = max(0.3, state["expected"] * span / 2.0)  # about half the step's expected time
            fraction = 0.9 * (start + span * (1.0 - math.exp(-(now - at) / settle)))
        else:
            # Steady to 90% in the expected time, then slower and slower: never full before the answer.
            ratio = (now - state["started"]) / max(0.5, state["expected"])
            fraction = 0.9 * ratio if ratio <= 1 else 0.9 + 0.08 * (1 - 1 / ratio)
        fraction = max(fraction, state.get("shown", 0.0))  # never backwards
        state["shown"] = fraction
        return fraction

    def _match_text(self, state):
        """The engine's real step, as the dock says it."""
        progress = getattr(self, "_progress", None) or {}
        if progress.get("generation") != state.get("generation") or not progress.get("step"):
            return None
        name, done, total = progress["step"]
        if name == "reading":
            text = "Reading frame from video file…" if state["endpoint"].endswith("/video") else "Reading picture…"
        elif name == "detecting":
            text = "Finding faces…"
        elif name in ("matching", "done") and total:
            text = "Matching faces · {} of {}".format(min(total, done + (1 if name == "matching" else 0)), total)
        else:
            return None
        return ("2/2 " if state.get("steps") == 2 else "") + text

    def _error_message(self, error, default):
        """An actionable toast for a failed request; `default` when there is nothing better to say.
        Server texts only in external mode: the internal engine has its own messages."""
        if not isinstance(error, ApiError):
            return default
        if error.status in (502, 422) and self.addon.getSetting("frame_source") == "auto":
            return default  # avoid recommending Screen capture after it failed or was unavailable
        if error.status == 502:
            return "The engine couldn\u2019t read the video from Kodi. Set Picture source to Screen capture."
        if error.status == 404 and not self.screen_mode():
            return "Picture source Video file needs a newer X-Ray server. Update it, or use Screen capture."
        if error.status == 422:
            return "The server can\u2019t read this picture source. Set Picture source to Screen capture."
        if self.engine_mode() != "external":
            return default
        if error.kind == "token":
            return "Finish Setup"
        if error.kind in ("refused", "unreachable"):
            return "Can\u2019t reach your X-Ray server. Check the server address."
        if error.status == 401:
            return "Finish Setup"
        if error.kind == "timeout":
            return "The X-Ray server took too long. Try a longer timeout."
        return default

    def _warn_low_space(self):
        """Once per Kodi session: the device is nearly full, so X-Ray clears its oldest saved data."""
        if getattr(self, "_space_warned", False) or not space.low():
            return
        self._space_warned = True
        self._tell("Under 300 MB free: X-Ray is clearing its oldest saved photos to make room.", seconds=6.0)

    # -- what X-Ray tells the user: on its own panel, never Kodi's toasts (owner, 2026-12-12) --
    _later = None
    _held = None  # (kind, text) of a request held before its dock existed (see _capture_and_send)
    _later_engine = None  # invalidated independently when the selected engine changes or recovers

    def _told(self, message):
        """What X-Ray said to the user lately (tests, support)."""
        told = self.__dict__.setdefault("told", [])
        told.append(message)
        del told[:-20]

    def _tell(self, message, seconds=4.0, engine=False):
        """On the panel when it is up (a band on its edge); otherwise kept for the next X-Ray
        press. Always in the log: what the user saw, for support."""
        self._told(message)
        overlay = self.overlay
        if overlay is not None and not overlay.closed and hasattr(overlay, "notice") \
                and overlay.notice(message, seconds):
            return
        xbmc.log("Kodi X-Ray: shown at the next X-Ray press: {}".format(message), xbmc.LOGINFO)
        if engine:
            self._later_engine = message
        else:
            self._later = message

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
        if self.setup_required:
            # Only a deliberate press can bring setup over playback. Do not
            # pause, capture a frame or queue a stale warning for the next press.
            xbmc.executebuiltin("RunScript(script.kodi.xray,setup)")
            return
        if self.overlay:
            # Panel already up: the X-Ray key resumes playback.
            self.close_overlay()
            if xbmc.getCondVisibility("Player.Paused"):
                play_pause(True)
            return
        if active_video_player_id() is None or not xbmc.getCondVisibility("VideoPlayer.IsFullscreen"):
            return
        pressed_at = time.monotonic()
        if self.engine_failures >= 2:
            self._engine_reset()  # automatic restarts had stopped: the user asks, one more attempt
        closing = self.overlay is not None
        self.close_overlay()
        # The X-Ray key takes over from the playback controls once. Estuary can open its pause
        # strip again while paused; only Screen capture needs to dismiss the seekbar for the picture.
        closing = self._close_osd("videoosd") or closing
        screen = self.screen_mode()
        self.generation += 1
        generation = self._press = self.generation
        # What this press closed can still be on screen when the picture is taken (_capture_clean).
        self._capture_settle = generation if closing else None
        self._new_attempt(generation)
        self._pause_wait = None
        self._start_analysis_timing(generation, pressed_at)
        self.due_at = None
        # Video file: the dock the instant the key is pressed (owner, 2026-12-12). Screen: the dock
        # right after the picture is taken (wait for the requested pause first):
        # RenderCapture there returns the picture with Kodi's GUI on it, and the dock's crew photos
        # were found as faces, shown as a "Possible" cast member (owner, 2026-12-13).
        if not screen:
            self._open_analysing("/api/v1/xray/video")
        if not xbmc.getCondVisibility("Player.Paused"):
            self._suppress_pause = True
            play_pause(False)
            # Let the paused frame settle. Measured on CB1 (20 Dec 2026): 0.15 s after the request the
            # picture was still the frame before in 3 of 6 pauses. _capture_clean's one more frame (the
            # seekbar that opens with the pause) makes it exact: don't merge the two waits.
            MONITOR.waitForAbort(0.15)
        if self.generation != generation or stopping():
            return  # Back, seek or shutdown can arrive while the pause settles
        if not screen:
            # The engine reads the frame from the file: asked from the next service step, so the
            # paused position is final (pause() would close the dock).
            self.due_at = time.monotonic()
            if not xbmc.getCondVisibility("Player.Paused"):
                self._pause_wait = (generation, self.due_at + 1.5)  # an answer before the pause is dropped
            self._set_state("waiting", active=False, count=0)
            return
        # 1.3.2: both screen paths need the actual pause, including explicit Surface capture.
        if not xbmc.getCondVisibility("Player.Paused"):
            self._pause_wait = (generation, time.monotonic() + 1.5)
            self.due_at = time.monotonic()
            return
        self._capture_and_send()

    def sync_file_server(self, automatic=False):
        """Only explicit Video file starts ahead. Automatic starts on a file request."""
        if self.setup_required:
            FILES.stop()
            return
        source = self.settings()["frame_source"]
        if source != ("auto" if automatic else "file") or active_video_player_id() is None:
            FILES.stop()
            return
        try:
            FILES.start("127.0.0.1" if self.engine_mode() == "internal" else "0.0.0.0")
        except OSError as exc:
            xbmc.log("Kodi X-Ray: video file server failed: {}".format(exc), xbmc.LOGWARNING)

    def _pause_ready(self):
        pending = getattr(self, "_pause_wait", None)
        if not pending:
            return True
        generation, deadline = pending
        now = time.monotonic()
        if generation != self.generation or stopping() or now >= deadline or not xbmc.getCondVisibility(
                "VideoPlayer.IsFullscreen"):
            self._pause_wait = None
            self._suppress_pause = False
            if self._press == generation:
                self._press = None  # given up: a later seek does not ask again
            if generation == self.generation and self._analysing_overlay():
                self.close_overlay()  # Video file: its dock is up since the key
                self._set_state("idle", active=False, count=0)
            return False
        if not xbmc.getCondVisibility("Player.Paused"):
            self.due_at = now + 0.05
            return False
        self._pause_wait = None
        return True

    def _request_scene(self):
        source = self.settings()["frame_source"]
        if source == "file":
            self._request_from_file()
        else:
            if source == "screen":
                FILES.stop()
            self._capture_and_send()

    def _automatic_active(self, generation):
        return (self.generation == generation and not stopping()
                and xbmc.getCondVisibility("Player.Paused"))

    def _retry_screen(self):
        """One recovery attempt, only if a learned preference skipped capture."""
        state = self._analysing
        preference = state.pop("preference", None) if state else None
        if not preference:
            return False
        skipped = preference.prefers_file
        preference.local_source_unavailable()
        if not skipped or not self._automatic_active(state["generation"]):
            return False
        self._capture_and_send(retry_screen=True)
        return True

    def _request_from_file(self, automatic_generation=None):
        """Picture source: Video file. The engine reads the paused frame from the video, which
        the add-on serves from Kodi; nothing is captured."""
        generation = self.generation
        settings = self.settings()
        automatic = automatic_generation is not None
        if automatic and (settings["frame_source"] != "auto" or not self._automatic_active(automatic_generation)):
            return
        self._time_stage("prepare")
        if self.engine_mode() == "internal" and not self.addon.getSetting("engine_path") \
                and engine_version_number() < VIDEO_FILE_ENGINE:
            if automatic and self._retry_screen():
                return
            self._set_state("unavailable", active=False, count=0)
            self._problem("Picture source Video file needs a newer Internal engine",
                          "Update it: Settings \u2192 Setup \u2192 Download or update Internal engine.")
            return
        if self._live_tv():
            if automatic and self._retry_screen():
                return
            self._set_state("unavailable", active=False, count=0)
            self._problem("Live TV has no video file", None if automatic else
                          "Set Picture source to Screen capture in X-Ray settings.")
            return
        media = current_media(include_file=True)
        if not media:
            # The dock is open since the press: it always ends with an answer or a reason (review).
            if automatic and self._retry_screen():
                return
            self._set_state("unavailable", active=False, count=0)
            self._problem("Couldn\u2019t tell what is playing. Try again.")
            return
        position = playback_position()
        if position is None and not MONITOR.waitForAbort(0.05):
            position = playback_position()
        if generation != self.generation or stopping() or (automatic and not self._automatic_active(generation)):
            return
        if position is None:
            if automatic and self._retry_screen():
                return
            self._set_state("unavailable", active=False, count=0)
            self._problem("Couldn’t read the paused time. Try again.")
            return
        path = media.pop("file", "")
        if automatic:
            # A plugin route is not the resolved media. Only the actual read proves seekability.
            if not path or path.lower().startswith(("plugin://", "pvr://", "stack://")):
                if self._retry_screen():
                    return
                self._set_state("unavailable", active=False, count=0)
                self._problem("Couldn’t share the video with the engine")
                return
            self.sync_file_server(automatic=True)
            if not self._automatic_active(automatic_generation):
                return
        else:
            self.sync_file_server()
        try:
            kodi_ip = "127.0.0.1" if self.engine_mode() == "internal" else kodi_address(settings["backend_url"])
            address, port = FILES.share(path)
        except (OSError, RuntimeError, IndexError) as exc:
            xbmc.log("Kodi X-Ray: video file server: {}".format(exc), xbmc.LOGWARNING)
            if automatic and self._retry_screen():
                return
            self._set_state("unavailable", active=False, count=0)
            self._problem("Couldn\u2019t share the video with the engine")
            return
        if generation != self.generation or stopping() or (automatic and not self._automatic_active(generation)):
            return
        payload = {
            "client_id": self.client_id,
            "media": media,
            "playback": {"position": position},
            "video_url": "http://{}:{}{}".format(kodi_ip, port, address),
            "color": video_color(),
        }
        if self._can_send() and settings["api_token"]:
            # A press before the ten-second warm-up can itself open the video.
            self._remember_open_video(self.playback_generation, payload["video_url"], settings)
        if generation != self.generation or stopping() or (automatic and not self._automatic_active(generation)):
            return
        self.last_payload, self.last_endpoint = payload, "/api/v1/xray/video"
        if not automatic:
            self._open_analysing("/api/v1/xray/video")
        self._warn_low_space()
        self._set_state("analyzing", active=False, count=0)
        self._dispatch()

    CAPTURE_HIDE_WAIT = 0.1  # s: an open dock, hidden, is gone from the screen (a few frames)
    CAPTURE_TICK = 0.05  # s: one rendered frame, even at 24 Hz
    # s: after a seek, from closing Kodi's seek bar (or OSD) to the picture. Measured on CB1 (21 Dec 2026,
    # paused): for up to 0.13 s RenderCapture still gave the picture from before the seek, 12 of 12
    # times; from 0.15 s on, and with nothing to close, always the new one.
    CAPTURE_SEEK_WAIT = 0.25
    CAPTURE_SETTLE_MAX = 1.0  # s: the longest wait for a closing dock or Kodi OSD
    CAPTURE_PLAYER_MAX = 3.0  # s: the longest wait for Kodi's caching or seeking to end

    @staticmethod
    def _gui_on_picture():
        # Not the seekbar: Kodi keeps it up while paused and shows it again at once when closed
        # (CB1 phase 4), so waiting for it always ran to the cap. It is a thin strip, never a face.
        return bool(HOME is not None and HOME.getProperty(PANEL_PROPERTY)) or xbmc.getCondVisibility(
            "Window.IsActive(videoosd)")

    @staticmethod
    def _player_busy():
        return xbmc.getCondVisibility("Player.Caching") or xbmc.getCondVisibility("Player.Seeking")

    def _capture_cancelled(self, generation):
        return stopping() or MONITOR.abortRequested() or self.generation != generation

    def _settle_for_capture(self, settle, last_wait, generation=None):
        """The one wait before a Screen capture. While Kodi caches or seeks, RenderCapture returns
        no video, only the GUI (CB1, phase 4): wait until both end, at most CAPTURE_PLAYER_MAX.
        CB1's RenderCapture includes Kodi's GUI: a dock or OSD that is closing could become faces
        (rc131): wait until none is up, at most CAPTURE_SETTLE_MAX. Then one more frame renders.
        Resume, stop, seek or Kodi's shutdown ends the wait at once (Neon gate #1).
        Returns the polls spent on each, for the attempt log line."""
        generation = self.generation if generation is None else generation
        polls = {"player": 0, "gui": 0}
        gui_limit = int(round(self.CAPTURE_SETTLE_MAX / self.CAPTURE_TICK)) if settle else 0
        for _ in range(int(round(self.CAPTURE_PLAYER_MAX / self.CAPTURE_TICK))):
            if self._capture_cancelled(generation):
                return polls
            if self._player_busy():
                polls["player"] += 1
            elif polls["gui"] < gui_limit and self._gui_on_picture():
                polls["gui"] += 1
            else:
                break
            if MONITOR.waitForAbort(self.CAPTURE_TICK):
                break
        if (settle or polls["player"]) and not self._capture_cancelled(generation):
            if settle and self._seeked:
                last_wait = max(last_wait, self.CAPTURE_SEEK_WAIT - sum(polls.values()) * self.CAPTURE_TICK)
            MONITOR.waitForAbort(last_wait)
        return polls

    def _capture_clean(self):
        """The paused picture without X-Ray's own panel on it. A dock already open (a press that
        waited for the engine) is hidden for the capture and shown again."""
        generation = self.generation
        closed = self._close_osd("videoosd", "seekbar")
        # A Surface (PixelCopy) frame never has Kodi's GUI on it: no GUI wait there (Sony, phase 4:
        # Estuary keeps its paused seekbar up, so the wait always ran to its cap).
        on_surface, self._capture_surface = getattr(self, "_capture_surface", None), None
        if on_surface is None:
            on_surface = surface.active()
        settle = not on_surface and (closed or getattr(self, "_capture_settle", None) == self.generation
                                     or self._gui_on_picture())
        self._capture_settle = None
        dock = self.overlay
        hidden = dock is not None and hasattr(dock, "hide_for_capture") and dock.hide_for_capture()
        try:
            started = time.monotonic()
            polls = self._settle_for_capture(hidden or settle, self.CAPTURE_HIDE_WAIT if hidden else self.CAPTURE_TICK,
                                             generation)
            self._capture_wait = dict(polls, ms=_ms(time.monotonic() - started))
            if self._capture_cancelled(generation):
                raise CaptureError("capture cancelled")  # discarded by _capture_and_send, never learned
            self._seeked = False
            return surface.capture() if on_surface else capture_video()
        finally:
            if hidden:
                dock.show_after_capture()

    def _automatic_file(self, generation, preference, notice=None):
        if self._automatic_active(generation):
            self._open_analysing("/api/v1/xray/video")
            if self._automatic_active(generation) and self._analysing:
                if notice:
                    self._tell(notice, 10.0)
                if preference:
                    self._analysing["preference"] = preference
                self._request_from_file(automatic_generation=generation)

    def _capture_and_send(self, retry_screen=False):
        automatic = self.addon.getSetting("frame_source") == "auto"
        generation = self.generation
        if stopping() or (automatic and not self._automatic_active(generation)):
            return
        preference = Preference(self.addon)
        if automatic and preference.prefers_file and not retry_screen and not self._live_tv():
            self._note_attempt(automatic={"decision": "video_file", "reason": "prefers_file"})
            self._automatic_file(generation, preference)
            return
        # Decided once per capture: _capture_clean takes the same picture path (Neon gate #7).
        on_surface = self._capture_surface = surface.active()
        self._capture_wait = None
        capture_started = time.monotonic()
        timing = self._current_timing()
        if timing:
            timing.switch("capture", capture_started)
        try:
            image, width, height = self._capture_clean()
        except (CaptureError, RuntimeError) as exc:
            self._time_stage("prepare")
            if self._capture_cancelled(generation):
                return
            self._note_attempt(wait=self._capture_wait)
            if automatic and not retry_screen:
                if not self._automatic_active(generation) or not xbmc.getCondVisibility("VideoPlayer.IsFullscreen"):
                    # Leaving playback is not evidence of an incompatible decoder.
                    if self._automatic_active(generation):
                        self._note_attempt(automatic={"decision": "video_file", "reason": "left_playback"})
                        self._automatic_file(generation, None)
                    return
                if on_surface:
                    # The Surface helper also fails on an all-black frame, a timeout or a lost window
                    # focus: inconclusive, answered through Video file and never learned.
                    self._note_attempt(automatic={"decision": "video_file", "reason": "surface_inconclusive",
                                                  "error": str(exc)})
                    self._automatic_file(generation, None)
                    return
                self._note_attempt(automatic={"decision": "video_file", "reason": "capture_failed",
                                              "error": str(exc)})
                warn = preference.capture_failed()
                notice = None
                if preference.prefers_file:
                    notice = "Video file enabled"
                    if warn:
                        notice += (". Screen capture used to work on this device. It failed twice. "
                                   "Please report this on GitHub and include a redacted debug log.")
                self._automatic_file(generation, None, notice)
                return
            self._open_analysing("/api/v1/xray/frame")  # the problem is said in the dock
            xbmc.log("Kodi X-Ray: {}".format(exc), xbmc.LOGWARNING)
            self._set_state("unavailable", active=False, count=0)
            if android_surface_video():
                xbmc.log("Kodi X-Ray: MediaCodec (Surface) is on: Kodi can't capture the picture", xbmc.LOGWARNING)
                self._problem("Can\u2019t capture video with MediaCodec (Surface)",
                              "In X-Ray settings, set Playback \u203a Picture source to Video file.")
            else:
                self._problem("Couldn\u2019t capture the frame")
            return
        self._time_stage("prepare")
        if generation != self.generation or stopping() or (automatic and not self._automatic_active(generation)):
            return
        if self._bool_setting("debug_logging", False):
            xbmc.log("Kodi X-Ray: screen capture {:.1f} ms".format(
                (time.monotonic() - capture_started) * 1000), xbmc.LOGINFO)
        attempt = self._note_attempt(path="surface" if on_surface else "render_capture", wait=self._capture_wait)
        if attempt is not None:
            attempt["time_ms"]["capture"] = _ms(playback_position())
            digest, luma = frame_digest(image)
            attempt.update(seeking=xbmc.getCondVisibility("Player.Seeking"),
                           caching=xbmc.getCondVisibility("Player.Caching"), width=width, height=height,
                           aspect=round(width / float(height), 4) if height else None, sha256=digest, luma=luma)
            if automatic:
                attempt["automatic"] = {"decision": "screen", "reason": "retry_screen" if retry_screen else "captured"}
        preference.captured()
        endpoint = "/api/v1/xray/frame"
        self._begin_analysing(endpoint)  # the dock opens after the picture: never in it

        def open_dock():
            self._show_analysing(endpoint)
            self._warn_low_space()
            self._step("Finding faces\u2026")

        media = current_media(include_file=False)
        if not media:
            self._show_analysing(endpoint)
            self._set_state("unavailable", active=False, count=0)
            self._problem("Couldn\u2019t tell what is playing. Try again.")
            return
        position = playback_position()
        payload = {
            "client_id": self.client_id,
            "media": media,
            "playback": {"position": position or 0.0},
            "image": FrameImage(image, frame_pack.pack),
            "pixel_format": "bgra",
            "width": width,
            "height": height,
            # A Surface (PixelCopy) frame is not a Dolby Vision tunnel frame (kodi.SURFACE_COLOR).
            "color": surface_color(video_color()) if on_surface else video_color(),
        }
        if on_surface:
            # Engine 28 draws the stretched 1920x1080 PixelCopy frame back to this aspect. Older
            # engines ignore the field (their request models drop unknown fields).
            aspect = display_aspect()
            if aspect is not None:
                payload["display_aspect"] = aspect
        if position is None:
            payload["use_cache"] = False
        if generation != self.generation or stopping() or (automatic and not self._automatic_active(generation)):
            return
        self.last_payload, self.last_endpoint = payload, endpoint
        self._set_state("analyzing", active=False, count=0)
        if self._can_send():
            # Phase 5 (S1): the request leaves first and the dock is built while it travels (the
            # usual overlap of I/O and UI). Answers are handled on this thread, after the dock.
            self._held = None
            self._dispatch()
            open_dock()
            # 1.4.6 (review): the engine can go in the moment between the two readiness checks;
            # what held the request is said in the dock, which did not exist yet.
            held, self._held = self._held, None
            if held is not None:
                self._step(held[1]) if held[0] == "step" else self._problem(held[1])
        else:
            open_dock()  # what holds the request (engine starting, a problem) is said in the dock
            self._dispatch()

    def open_person(self, person_id, name):
        target = self.person_target()
        if target == "library" and not self._open_in_library(name):
            fallback = self._first_app() if (self.addon.getSetting("person_page") or "auto") == "auto" else None
            if not fallback:
                self._tell("{} isn\u2019t in your library".format(name))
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
            self._tell("POV isn’t installed: change Settings › Playback › Person page")
            return
        xbmc.executebuiltin(
            "RunPlugin(plugin://plugin.video.pov/?{})".format(urllib.parse.urlencode(params))
        )

    def _missing(self, addon_id, label):
        if xbmc.getCondVisibility("System.HasAddon({})".format(addon_id)):
            return False
        self._tell("{} isn’t installed: change Settings › Playback › Person page".format(label))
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
            self._tell("No TMDb id for {}".format(name))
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

    PROGRESS_EVERY = 0.25  # seconds between two looks at the engine's progress
    STEP_ORDER = {"reading": 1, "detecting": 2, "matching": 3, "done": 4}

    def _request_owner(self):
        if self.engine_mode() == "internal":
            return self.playback_generation, "internal", ENGINE.serial
        return (self.playback_generation, "external", self.addon.getSetting("backend_url").rstrip("/"),
                server_profiles.credential_for(self.addon))

    def _raw_frames(self):
        """Whether the engine takes the frame's own bytes: the Internal engine that runs, or the
        External one as its last session start reported it (custom servers report none)."""
        if self.engine_mode() == "internal":
            version = getattr(ENGINE, "version", 0)
        else:
            version = external_engine.snapshot(self.addon.getSetting("backend_url")).get("version")
        return (version or 0) >= RAW_FRAME_ENGINE

    def _long_way(self):
        """An External engine from a TV or box, usually on Wi-Fi (Android). Elsewhere the way is
        short (Internal engine) or fast (wired), and packing the frame would cost more."""
        return self.engine_mode() != "internal" and xbmc.getCondVisibility("System.Platform.Android")

    def _packed_frames(self):
        return (self._long_way() and (external_engine.snapshot(self.addon.getSetting("backend_url")).get("version") or 0)
                >= PACKED_FRAME_ENGINE)

    def _spawn(self, kind, generation, path, payload):
        settings = self.settings()
        owner = self._request_owner()
        if kind != "session" and not self._can_send():
            if kind == "xray" and self._analysing and self._analysing.get("requests"):
                self._analysing["requests"] -= 1  # readiness gate, no request was sent
            if self._analysing and self._analysing["last"] is not None:
                self._show(self._analysing["last"])
                return
            if self.engine_starting or self._restart_engine("not ready", quiet=True):
                self.retry_generation, self.retry_pending = self.generation, True
                self._time_stage("retry_wait")
                self._step("Starting the Internal engine…")
                self._held = ("step", "Starting the Internal engine…")
            else:
                self._set_state("unavailable", active=False, count=0)
                message = self.engine_message or "Internal engine is not ready. Try again."
                self._problem(message)
                self._held = ("problem", message)
            return
        done = threading.Event()
        if kind == "xray":
            # engine-v15: the engine says which step it is at; older ones ignore the id (the bar
            # then fills by time alone).
            payload = dict(payload, progress_id=uuid.uuid4().hex[:16])
            self._progress = {"generation": generation, "engine": None, "portraits": None,
                              "id": payload["progress_id"]}
            if self._analysing:
                self._analysing["progress_id"] = payload["progress_id"]
        attempt = self._attempt_for_send(generation, path, payload) if kind == "xray" else None
        # Engines before 29 take the frame only as Base64 in JSON: they keep that path.
        sent_to = RAW_FRAME if path == "/api/v1/xray/frame" and self._raw_frames() else path
        options = {"packed": True} if sent_to == RAW_FRAME and self._packed_frames() else {}

        request_times = {"roundtrip": 0.0, "portraits": 0.0} if kind == "xray" and self._current_timing() else None
        stages = (request_times,) if request_times is not None else ()

        def work():
            nonlocal attempt
            try:
                if kind == "session" and generation != self.playback_generation:
                    return
                if owner != self._request_owner() or not self._can_send():
                    raise ApiError("engine no longer available", refused=True)
                if not settings["api_token"]:
                    raise ApiError("API token is not configured", kind="token")
                # Session start looks up TMDb credits and aliases (several
                # seconds on a new title); the pause request itself is fast.
                # Video file: decoding one 4K HEVC frame on a small CPU takes several seconds.
                timeout = max(settings["timeout"], self.SESSION_TIMEOUT_MIN) if kind == "session" or path == "/api/v1/xray/video" \
                    else (min(settings["timeout"], 5) if kind == "gallery" else settings["timeout"])
                api = XRayApi(settings["backend_url"], settings["api_token"], timeout)
                request_started = time.monotonic()
                try:
                    result = api.get(path) if payload is None else api.post(sent_to, payload, **options)
                finally:
                    if request_times is not None:
                        request_times["roundtrip"] = time.monotonic() - request_started
                if kind == "xray" and self._bool_setting("debug_logging", False):
                    # 1.3.1: round trip includes encoding, transfer and engine processing.
                    steps, since = [], request_started
                    for name, at in getattr(api, "steps", ()):  # where it goes: a TV's Wi-Fi, or the engine
                        steps.append("{} {:.0f}".format(name, (at - since) * 1000))
                        since = at
                    xbmc.log("Kodi X-Ray: analysis round trip {:.1f} ms ({})".format(
                        (time.monotonic() - request_started) * 1000, ", ".join(steps)), xbmc.LOGINFO)
                    xbmc.log("Kodi X-Ray: result {} people, {} unknown, {} ms: {}".format(
                        len(result.get("people", [])), result.get("unknown_faces", 0), result.get("latency_ms"),
                        [(p.get("actor", {}).get("name"), p.get("similarity"), p.get("accepted"))
                         for p in result.get("people", [])]), xbmc.LOGINFO)
                if attempt is not None:
                    attempt, logged = None, attempt
                    self._log_attempt(logged, result)
                done.set()  # the engine has answered: no more looks at its progress
                if kind == "xray" and settings["show_portrait"]:
                    portraits_started = time.monotonic() if request_times is not None else None
                    # A short analysis can beat the first progress poll. Use its
                    # actual boxes while the matching portraits are in flight.
                    state = self._progress
                    previous = (self._analysing or {}).get("last")
                    if state and state.get("id") == payload["progress_id"] and generation == self.generation \
                            and owner == self._request_owner() and (not previous or self._same_picture(previous, result)):
                        boxes = [p.get("bbox") for p in result.get("people", [])[:MAX_SWEEPS]]
                        if result.get("gallery_queued") or self._session_pending:
                            boxes.extend((result.get("unknown_boxes") or [])[:MAX_SWEEPS])
                        state["portrait_faces"] = (time.monotonic(), pending_faces(dict(result, pending_boxes=boxes)))
                    try:
                        self._add_portraits(api, result, settings["photo_cache_bytes"],
                                            lambda got, total: self._photo_progress(generation, payload["progress_id"],
                                                                                   got, total))
                    finally:
                        if request_times is not None:
                            request_times["portraits"] = time.monotonic() - portraits_started
                        if state is not None and state.get("id") == payload["progress_id"]:
                            state.pop("portrait_faces", None)
                self.results.put((kind, generation, result, None, owner, *stages))
                if kind == "session" and self._long_way():
                    frame_pack.warm()  # loading Pillow is not left to the first press
            except Exception as exc:
                if attempt is not None:
                    self._log_attempt(attempt, None, exc)
                self.results.put((kind, generation, None, exc, owner, *stages))  # see _engine_lost
            finally:
                done.set()
                if path == "/api/v1/xray/video" and payload.get("video_url") and owner != self._request_owner():
                    self._send_close(payload["video_url"], settings["backend_url"], settings["api_token"])

        self._thread(work, "kodi-xray-{}".format(kind))
        if kind == "xray":  # after the request (a test that runs threads one by one never waits here)
            self._thread(lambda: self._watch_progress(settings, payload["progress_id"], generation, done),
                         "kodi-xray-progress")

    def _new_attempt(self, generation):
        """Debug logging only: one record per X-Ray press, logged once per request it sends."""
        self._attempt = None
        if self._bool_setting("debug_logging", False):
            self._attempt = {"generation": generation, "version": self.addon.getAddonInfo("version"),
                             "engine": self.engine_mode(), "source": picture_source(self.addon),
                             "time_ms": {"press": _ms(playback_position())}}

    def _note_attempt(self, **fields):
        attempt = getattr(self, "_attempt", None)
        if attempt is None or attempt["generation"] != self.generation:
            return None
        attempt.update(fields)
        return attempt

    def _attempt_for_send(self, generation, path, payload):
        attempt = getattr(self, "_attempt", None)
        if attempt is None or attempt["generation"] != generation or payload is None:
            return None
        record = dict(attempt, id=payload.get("progress_id"), color=payload.get("color"),
                      path="video_file" if path.endswith("/video") else attempt.get("path"))
        record["time_ms"] = dict(attempt["time_ms"], send=_ms(playback_position()))
        del record["generation"]
        return record

    @staticmethod
    def _log_attempt(attempt, result, error=None):
        if result is not None:
            people = result.get("people") or []
            accepted = sum(1 for person in people if person.get("accepted"))
            attempt.update(cache_hit=result.get("cache_hit"), accepted=accepted, possible=len(people) - accepted,
                           unknown=result.get("unknown_faces", 0))
        else:
            attempt["error"] = str(error)
        xbmc.log("Kodi X-Ray: attempt {}".format(json.dumps(attempt, sort_keys=True)), xbmc.LOGINFO)

    def _watch_progress(self, settings, progress_id, generation, done):
        """While the engine works: its step, a few times a second (a short timeout: a slow look
        never holds anything up)."""
        api = XRayApi(settings["backend_url"], settings["api_token"], 2)
        while not done.wait(self.PROGRESS_EVERY) and not STOP.is_set():
            if generation != self.generation or not self._can_send() or (
                    self.engine_mode() == "internal" and settings["api_token"] != ENGINE.token):
                return
            try:
                answer = api.get("/api/v1/xray/progress/" + progress_id)
            except Exception:
                continue  # not started yet (404), or an engine without progress: the bar goes by time
            state = getattr(self, "_progress", None)
            # Only this request's own progress (a slow look from the one before must not land
            # here), and never a step back: reading, finding faces, matching (CB1, 2026-12-12).
            if state and state["generation"] == generation == self.generation and state.get("id") == progress_id \
                    and isinstance(answer, dict) and not done.is_set():
                try:
                    step = (str(answer.get("step") or ""), int(answer.get("faces_done") or 0),
                            int(answer.get("faces_total") or 0))
                    if self.STEP_ORDER.get(step[0], 0) < self.STEP_ORDER.get((state.get("step") or ("",))[0], 0):
                        continue
                    state["engine"] = (float(answer["fraction"]), float(answer["next"]), time.monotonic())
                    state["step"] = step
                    state["pending"] = pending_faces(answer) if step[0] == "matching" else None
                except (KeyError, TypeError, ValueError):
                    pass

    def _photo_progress(self, generation, progress_id, got, total):
        state = getattr(self, "_progress", None)
        if state is not None and state.get("generation") == generation and state.get("id") == progress_id:
            state["portraits"] = (got, total)

    @classmethod
    def _add_portraits(cls, api, result, cache_bytes=10 << 20, on_photo=None):
        """The panel's photos are a cache: the most recently used up to `cache_bytes`. Short of
        space, the oldest go first, one at a time, before a new one is saved. `on_photo(got,
        total)` moves the progress bar."""
        portrait_dir = xbmcvfs.translatePath("special://profile/addon_data/script.kodi.xray/portraits")
        os.makedirs(portrait_dir, exist_ok=True)
        people = result.get("people", [])
        missing = {}  # target -> (actor_id, people): one download per photo
        for person in people:
            actor_id = person.get("actor", {}).get("id")
            if not actor_id:
                continue
            name = hashlib.sha256(str(actor_id).encode("utf-8")).hexdigest() + ".jpg"
            target = os.path.join(portrait_dir, name)
            try:
                if os.path.isfile(target):
                    os.utime(target)  # mark as recently used
                    person["portrait"] = target
                else:
                    missing.setdefault(target, (actor_id, []))[1].append(person)
            except OSError:
                continue
        done = len(people) - sum(len(waiting) for _, waiting in missing.values())
        if on_photo is not None:
            on_photo(done, len(people))
        if missing:
            make_room(portrait_dir)

            def fetch(item):
                target, (actor_id, waiting) = item
                try:
                    api.download_portrait(actor_id, target)
                    for person in waiting:
                        person["portrait"] = target
                except (ApiError, OSError):
                    pass
                return len(waiting)

            # 1.4.6: the missing photos come in together (each is a request of its own),
            # and the panel still opens once, with all of them.
            with ThreadPoolExecutor(max_workers=PORTRAIT_DOWNLOADS, thread_name_prefix="xray-portrait") as pool:
                for future in as_completed([pool.submit(fetch, item) for item in missing.items()]):
                    done += future.result()
                    if on_photo is not None:
                        on_photo(done, len(people))
        prune_portraits(portrait_dir, cache_bytes)

    @staticmethod
    def _close_osd(*windows):
        """True when one of them was open."""
        closed = False
        for osd in windows:
            if xbmc.getCondVisibility("Window.IsActive({})".format(osd)):
                xbmc.executebuiltin("Dialog.Close({},true)".format(osd))
                closed = True
        return closed

    def _partial_fraction(self, state):
        """Form 1 A: use only counts or progress already reported for this step.
        The loading dock's time estimate is not a measurement."""
        if state["phase"] in ("photos", "legacy"):
            info = self._media_now() or {}
            ready, queued = info.get("ready", 0), info.get("queued", 0)
            if queued > 0:
                return ready / float(ready + queued)
        if state["phase"] == "match":
            progress = self._progress or {}
            if progress.get("generation") == state["generation"]:
                if progress.get("portraits"):
                    got, total = progress["portraits"]
                    return got / float(total) if total else None
                if progress.get("engine"):
                    return progress["engine"][0]
        return None

    def _show(self, result, partial=False):
        dock = self._analysing_overlay()
        analysis = self._analysing
        if stopping():
            self.close_overlay()
            return  # never open a window while Kodi is stopping the service
        if analysis and not self._active_analysis() and analysis["phase"] != "capture":
            return
        if analysis and not partial:
            self._time_stage("panel")
        if self.overlay is None or self._adapter is None:
            self._adapter = load_adapter()
        if not xbmc.getCondVisibility(self._adapter.visibility_condition()):
            self.close_overlay()
            return  # Kodi's playback controls may have opened since the last service tick
        if analysis and not partial:
            self._finished_generation = self.generation
            self._progress = None
            self._analysing = None
        result["crew"] = result.get("crew", []) if self._bool_setting("show_crew", True) else []
        progress = self._partial_fraction(analysis) if partial else None
        if analysis and analysis.get("visible"):
            # Form 1: never replace the input dialog or jump out of All Cast / Info.
            if self.overlay.refresh_result(result, partial=partial, progress=progress):
                self._shown(result, analysis, partial)
            return
        media_key = result.get("media_key", "")
        loader = (lambda fresh=False: self._load_cast(media_key, fresh)) if media_key else None
        if dock is not None and hasattr(dock, "show_result"):
            if dock.show_result(result, loader, info_loader=self.load_person_info, on_title=self.open_title,
                                partial=partial, progress=progress):
                self._shown(result, analysis, partial)
            return
        self.close_overlay()
        # Always a panel, even with nobody found: it says so and offers All cast.
        self.overlay = create_overlay(result, self._adapter, self.settings())
        self.overlay.show()
        if stopping():
            self.close_overlay()  # the overlay's close() takes its abort path while stopping
            return
        self.overlay.activate(self.open_person, self._overlay_closed, loader,
                              info_loader=self.load_person_info, on_title=self.open_title)
        self._shown(result, analysis)

    def _shown(self, result, analysis=None, partial=False):
        self.last_people = result.get("people", [])
        self.last_crew = result.get("crew", [])
        self._last_result = result  # to bring the panel back after a page in Kodi's library
        self._set_state("ready", active=True, count=len(self.last_people))
        HOME.setProperty("XRay.MediaKey", result.get("media_key", ""))
        if analysis and analysis.get("generation") == self.generation and "requested_at" in analysis:
            source = "file" if analysis["endpoint"].endswith("/video") else "screen"
            now = time.monotonic()
            elapsed = (now - analysis["requested_at"]) * 1000
            if self._bool_setting("debug_logging", False):
                timing = self._current_timing()
                if timing and not partial:
                    xbmc.log("Kodi X-Ray: {} final stages (ms), {}".format(source, timing.report(now)), xbmc.LOGINFO)
                xbmc.log("Kodi X-Ray: {} {} panel {:.0f} ms, people={}, analyses={}".format(
                    source, "partial" if partial else "final", elapsed, len(self.last_people),
                    analysis.get("requests", 0)), xbmc.LOGINFO)
            if analysis.get("visible"):
                return  # Diagnostics measures the first panel, once per press
            analysis["visible"] = True
            diagnostics.record_analysis(self.addon, self.engine_mode(), source, elapsed,
                                        result.get("latency_ms"), result.get("cache_hit"))

    def _load_cast(self, media_key, fresh=False):
        """Cast lists for the All cast view (fetched on demand, cached per title): the engine's
        whole answer (cast, scope, the whole series). `fresh` asks again (series photo count)."""
        cache = self.__dict__.setdefault("_cast_cache", {})
        if fresh or media_key not in cache:
            settings = self.settings()
            if not self._can_send():
                return {}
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
            pending, self._analysing = self._analysing, None
            self._progress = None
            if getattr(overlay, "cancelled", False) or (pending and pending["generation"] == self.generation):
                self.generation += 1  # Back while the faces were checked: that answer is not shown
                self.due_at = self._pause_wait = None  # the Video file dock can close before its first request
                self.retry_pending = False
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


PORTRAIT_DOWNLOADS = 4  # missing panel photos fetched at once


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


def prune_portraits(portrait_dir, limit_bytes):
    """The most recently used photos up to `limit_bytes`; over it, the oldest go until 90 % of it
    is left (not one deletion per new photo). One listing; photos used in the last minute stay."""
    try:
        files = []
        with os.scandir(portrait_dir) as entries:
            for entry in entries:
                if entry.name.endswith(".jpg") and entry.is_file():
                    info = entry.stat()
                    files.append((info.st_mtime, info.st_size, entry.path))
    except OSError:
        return
    total = sum(size for _, size, _ in files)
    if total <= limit_bytes:
        return
    recent = time.time() - 60
    for mtime, size, path in sorted(files):
        if total <= limit_bytes * 0.9 or mtime >= recent:
            break
        try:
            os.remove(path)
            total -= size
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
    # 1.2.1 (owner): Kodi's background progress has no Cancel button that
    # looks like an acknowledgement when the download ends.
    dialog = xbmcgui.DialogProgressBG()
    monitor = MONITOR
    already = HOME.getProperty("XRay.Downloading") == "true"
    HOME.setProperty("XRay.Downloading", "true")
    last = None

    def progress(percent):
        nonlocal last
        if percent != last:
            if percent < 76:
                stage = "Downloading the Internal engine\u2026"
            elif percent < 80:
                stage = "Verifying the download\u2026"
            elif percent < 98:
                stage = "Unpacking the Internal engine\u2026"
            else:
                stage = "Installing the Internal engine\u2026"
            dialog.update(percent, "Kodi X-Ray", stage)
            last = percent
        return monitor.abortRequested()

    state = "error"
    try:
        dialog.create("Kodi X-Ray", "Checking for the Internal engine\u2026")
        state, message = download_engine(progress, force=force)
    finally:
        if state == "installed":
            HOME.setProperty("XRay.RestartEngine", "true")
        try:
            if state == "installed" and not monitor.abortRequested():
                dialog.update(100, "Kodi X-Ray", message)
                monitor.waitForAbort(1.5)  # show the build numbers without holding up the service
        finally:
            try:
                dialog.close()
            finally:
                if not (state == "busy" and already):
                    HOME.clearProperty("XRay.Downloading")  # keep Home behind the progress dialog
    if state == "cancelled" or monitor.abortRequested():
        return None  # interrupted by shutdown: never a modal dialog then
    if state == "installed":
        xbmc.log("Kodi X-Ray: {}".format(message), xbmc.LOGINFO)  # the start page shows the engine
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
        self.controller.settings_changed()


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


def _initialize_service_settings():
    """Keep the service's startup settings writes in the shared First Setup lock."""
    try:
        migrate_settings(xbmcaddon.Addon())
    except Exception as exc:
        xbmc.log("Kodi X-Ray: settings migration skipped: {}".format(exc), xbmc.LOGWARNING)
    try:
        install_default_key(xbmcaddon.Addon())
        sync_key_name()
    except Exception as exc:  # never block the service on this
        xbmc.log("Kodi X-Ray: default key not installed: {}".format(exc), xbmc.LOGWARNING)


def run_service():
    from .first_run import apply_defaults
    from .setup_profile import Stage
    HOME.clearProperty("XRay.SetupChanged")
    HOME.clearProperty("XRay.WebBridge")
    profile = apply_defaults(service_setup=_initialize_service_settings)
    controller = Controller()
    controller.setup_required = profile.stage != Stage.COMPLETE
    monitor = XRayMonitor(controller)
    player = XRayPlayer(controller)
    HOME.setProperty("XRay.Service", "true")
    try:
        from . import maintenance

        maintenance.drop_saved_analyses_once()  # before the engine opens its database
    except Exception as exc:
        xbmc.log("Kodi X-Ray: saved answers not cleared: {!r}".format(exc), xbmc.LOGWARNING)
    try:
        # Owner 2026-12-16 (profile backups): a downloaded engine holds plain files only, also
        # with an External engine selected, updates off or no internet.
        from .engine import repair_engine

        repair_engine()
    except Exception as exc:
        xbmc.log("Kodi X-Ray: engine folder check failed: {!r}".format(exc), xbmc.LOGWARNING)
    controller.start_engine()  # once at Kodi start: its face models are checked; it stops when idle
    controller.sync_file_server()
    try:
        # In internal mode the engine thread starts the session once it answers.
        if not controller.setup_required and active_video_player_id() is not None:
            controller._playing = True
            if controller.engine_mode() != "internal":
                controller.session_start()
            controller._warm_video_file()  # Video file: shared and opened ahead as at a playback start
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
            if _wait(monitor, controller.overlay is not None,
                     lambda: (controller._press_again or HOME.getProperty("XRay.Manual") == "true"
                              or not controller.results.empty())):
                break
    finally:
        _shutdown(controller)


def _wait(monitor, panel_open, due=None):
    """0.1 s between service steps. Kodi runs the panel's key callbacks only between the slices of
    a wait (up to 100 ms each), so while the panel is up the wait is cut in 20 ms slices: a key
    lands within a slice instead of up to 100 ms later (most felt at 23.976/24/25 Hz, where every
    shown change already waits for a slower frame). The step itself then comes every 40 ms, one
    frame at 25 fps: the dock's bar moves once a frame, evenly.

    1.4.6: `due` (an X-Ray press, or an engine answer waiting to be shown) ends the wait at the
    next slice: the closed wait is cut in 25 ms slices, so a press starts ~50 ms sooner on average
    and an answer is drawn ~10 ms sooner; one property read per slice."""
    slices, step = (PANEL_SLICES, 0.02) if panel_open else (CLOSED_SLICES, 0.1 / CLOSED_SLICES)
    for index in range(slices):
        if monitor.waitForAbort(step):
            return True
        if due is not None and index < slices - 1 and due():
            return False
    return False


PANEL_SLICES = 2  # 2 x 20 ms
CLOSED_SLICES = 4  # 4 x 25 ms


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

        # The panel's dialog goes first: if Kodi kills the script before it is
        # closed, the dialog stays open and swallows every key.
        for name, step in (("panel", controller.close_overlay),
                           ("keys", lambda: set_panel_keys(False)),  # Kodi's colour buttons back
                           ("engine", ENGINE.terminate),  # also ends requests to the local engine at once
                           ("files", FILES.stop),
                           ("requests", close_all),       # and to an external server
                           ("download", end_download)):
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
            HOME.clearProperty("XRay.WebBridge")
            HOME.clearProperty("XRay.WebOff")
            for prop in ("XRay.CheckingConnection", "XRay.TestConnection", "XRay.ConnectionDone"):
                HOME.clearProperty(prop)
            if controller.__dict__.get("_engine_update", {}).get("flagged"):
                HOME.clearProperty("XRay.Downloading")  # an update cut short: not shown as running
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
    xbmcgui.Dialog().ok("Kodi X-Ray", "X-Ray service isn\u2019t running. Restart Kodi or re-enable the add-on.")
