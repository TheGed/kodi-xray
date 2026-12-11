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

from .api import ApiError, XRayApi
from .keymap import current_key, install_default_key, sync_key_name
from .engine import Engine, download_engine, engine_asset, internal_supported
from .kodi import (
    CaptureError,
    active_video_player_id,
    capture_video,
    current_media,
    json_rpc,
    video_color,
    kodi_version,
    platform_name,
    playback_position,
)
from .overlay import create_overlay
from .theme import load_adapter


HOME = xbmcgui.Window(10000)
ENGINE = Engine()


class Controller:
    def __init__(self):
        self.addon = xbmcaddon.Addon()
        self.client_id = self._client_id()
        self.generation = 0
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
        self._set_state("idle", active=False, count=0)

    def _client_id(self):
        label = xbmc.getInfoLabel("System.FriendlyName") or platform_name()
        return "{}-{}".format(label.replace(" ", "-").lower(), uuid.getnode())[:128]

    def settings(self):
        api_token = self.addon.getSetting("api_token")
        if api_token == "__not_configured__":
            api_token = ""
        backend_url = self.addon.getSetting("backend_url").rstrip("/")
        if self.engine_mode() == "internal":
            backend_url, api_token = ENGINE.url, ENGINE.token
        return {
            "backend_url": backend_url,
            "api_token": api_token,
            "timeout": float(self.addon.getSetting("timeout") or 5),
            "panel_style": self.addon.getSetting("panel_style") or "bottom",
            "match_score": self.addon.getSetting("match_score") or "percentage",
            "show_actor": self._bool_setting("show_actor", True),
            "show_character": self._bool_setting("show_character", True),
            "show_portrait": self._bool_setting("show_portrait", False),
            "show_unknown": self._bool_setting("show_unknown", False),
            "face_outlines": self._bool_setting("face_outlines", False),
            "style_button": self.addon.getSetting("style_button"),
            "score_button": self.addon.getSetting("score_button"),
            # "screen": frames come from Kodi screenshots and no file/URL is sent
            # (works for add-on streams); "file": upstream NFS mode.
            "frame_source": self.addon.getSetting("frame_source") or "screen",
            "person_page": self.person_target(),
            "key_name": current_key(),
            "portrait_cache_max": int(self.addon.getSetting("portrait_cache_max") or 100),
        }

    def engine_mode(self):
        mode = self.addon.getSetting("engine_mode") or "internal"
        return "external" if mode == "external" or not internal_supported() else "internal"

    def start_engine(self):
        """Start the internal engine (if selected) and wait for it in the background."""
        self.addon = xbmcaddon.Addon()
        if self.engine_mode() != "internal":
            ENGINE.stop()
            if (self.addon.getSetting("engine_mode") or "internal") == "internal":
                self._notify("Internal engine isn't available here; set an external server", warning=True)
            return
        port = int(self.addon.getSetting("engine_port") or 8789)
        error = ENGINE.start(self.addon.getSetting("engine_path"), port, self.addon.getSetting("tmdb_token"))
        if error and not self.addon.getSetting("engine_path") and engine_asset():
            if xbmcgui.Dialog().yesno("Kodi X-Ray", "The recognition engine (about 135 MB) is not installed yet. Download it now?"):
                error = install_engine() or ENGINE.start("", port, self.addon.getSetting("tmdb_token"))
        if error:
            xbmc.log("Kodi X-Ray: {}".format(error), xbmc.LOGWARNING)
            self._notify("Engine not available: see Settings", warning=True)
            return

        def ready():
            if ENGINE.wait_ready():
                if active_video_player_id() is not None:
                    self.session_start()
            else:
                self._notify("Engine failed to start (engine.log)", warning=True)

        threading.Thread(target=ready, name="kodi-xray-engine", daemon=True).start()

    def _bool_setting(self, setting_id, default):
        value = self.addon.getSetting(setting_id)
        if not value:
            return default
        return value.strip().lower() in ("true", "1", "yes", "on")

    def screen_mode(self):
        return self.settings()["frame_source"] != "file"

    def session_start(self):
        media = current_media(include_file=not self.screen_mode())
        if not media:
            return
        payload = {
            "client_id": self.client_id,
            "kodi_version": kodi_version(),
            "platform": platform_name(),
            "media": media,
        }
        self._spawn("session", self.generation, "/api/v1/session/start", payload)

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
        if xbmc.getCondVisibility("Window.IsMediaWindow"):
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
            try:
                handle = xbmcvfs.File(path)
                match = self.PLUGIN.search(handle.read()[:2048])
                handle.close()
                if match:
                    return match.group(1).lower()
            except Exception:
                pass
        if xbmc.getInfoLabel("VideoPlayer.DBID") or not re.match(r"https?://", path, re.I):
            return "local"
        return self.last_plugin or "addon"

    def playback_started(self):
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

    def _watch_return(self):
        watch = self.return_watch
        if not watch:
            return
        if time.monotonic() - watch["at"] > 1800 or not xbmc.getCondVisibility("Player.HasVideo"):
            self.return_watch = None
            return
        in_page = (xbmc.getCondVisibility("Window.IsActive(videos)")
                   and xbmc.getInfoLabel("Container.FolderPath").startswith(watch["prefix"]))
        if in_page:
            watch["seen"] = True
        elif watch["seen"] and not xbmc.getCondVisibility("Window.IsActive(fullscreenvideo)"):
            # Back from the person page: return to the paused video, not Kodi's Videos menu.
            self.return_watch = None
            xbmc.executebuiltin("ActivateWindow(fullscreenvideo)")

    def _open_videos(self, url, prefix):
        self.close_overlay()
        self._set_state("ready", active=False, count=0)
        self.return_watch = {"prefix": prefix, "seen": False, "at": time.monotonic()}
        xbmc.executebuiltin('ActivateWindow(Videos,"{}",return)'.format(url))

    def tick(self):
        self._track_browsing()
        self._watch_return()
        if HOME.getProperty("XRay.RestartEngine") == "true":
            HOME.clearProperty("XRay.RestartEngine")
            self.start_engine()
        if HOME.getProperty("XRay.Manual") == "true":
            HOME.clearProperty("XRay.Manual")
            self.manual_trigger()
        if self.overlay and not xbmc.getCondVisibility(load_adapter().visibility_condition()):
            self.close_overlay()
        if self.due_at is not None and time.monotonic() >= self.due_at:
            self.due_at = None
            self._request_scene()
        while True:
            try:
                kind, generation, result, error = self.results.get_nowait()
            except queue.Empty:
                break
            if kind == "session":
                if error:
                    xbmc.log("Kodi X-Ray: session start failed: {}".format(error), xbmc.LOGWARNING)
                    self._notify("Face recognition unavailable", warning=True)
                else:
                    HOME.setProperty("XRay.Ready", "true")
                    queued = (result or {}).get("gallery_queued", 0)
                    if queued:
                        # Only when photos are really being fetched (first time for a title).
                        self._notify("Getting cast photos ({})…".format(queued), duration=3000)
                continue
            if generation != self.generation or not xbmc.getCondVisibility("Player.Paused"):
                continue
            if error:
                xbmc.log("Kodi X-Ray: request failed: {}".format(error), xbmc.LOGWARNING)
                self._set_state("unavailable", active=False, count=0)
                self._notify("Face analysis failed", warning=True)
                continue
            found = result.get("people", [])
            people = sum(1 for person in found if person.get("accepted", True))
            possible = len(found) - people
            unknown = result.get("unknown_faces", 0)
            if people or possible:
                parts = []
                if people:
                    parts.append("1 person recognised" if people == 1 else "{} people recognised".format(people))
                if possible:
                    parts.append("{} possible".format(possible))
                self._notify(" · ".join(parts))
            elif unknown:
                self._notify("No faces recognised")
            else:
                self._notify("No faces found")
            self._show(result)

    def _notify(self, message, warning=False, duration=None):
        icon = xbmcgui.NOTIFICATION_WARNING if warning else xbmcgui.NOTIFICATION_INFO
        duration = duration or (3000 if warning else 1800)
        xbmcgui.Dialog().notification("X-RAY", message, icon, duration, False)

    def manual_trigger(self):
        """X-Ray key: first press pauses and shows who is on screen; a second
        press while the panel is up resumes playback. People are chosen on
        the panel itself with the arrows and OK."""
        if self.overlay:
            # Panel already up: the X-Ray key resumes playback.
            self.close_overlay()
            if xbmc.getCondVisibility("Player.Paused"):
                xbmc.Player().pause()
            return
        if active_video_player_id() is None or not xbmc.getCondVisibility("VideoPlayer.IsFullscreen"):
            return
        self.close_overlay()
        # The seek bar/OSD would hide the panel at once; the capture is
        # video-only, so closing it does not change the frame.
        for osd in ("videoosd", "seekbar"):
            if xbmc.getCondVisibility("Window.IsActive({})".format(osd)):
                xbmc.executebuiltin("Dialog.Close({},true)".format(osd))
        if not xbmc.getCondVisibility("Player.Paused"):
            self._suppress_pause = True
            xbmc.Player().pause()
            xbmc.Monitor().waitForAbort(0.15)  # let the paused frame settle
        if not self.screen_mode():
            self.pause(manual=True)
            return
        self.generation += 1
        self.due_at = None
        self._notify("Capturing frame…", duration=800)
        self._capture_and_send()

    def _request_scene(self):
        if self.screen_mode():
            self._capture_and_send()
            return
        media = current_media()
        if not media:
            return
        payload = {
            "client_id": self.client_id,
            "media": media,
            "playback": {"position": playback_position()},
        }
        self._set_state("analyzing", active=False, count=0)
        self._spawn("xray", self.generation, "/api/v1/xray", payload)

    def _capture_and_send(self):
        try:
            image, width, height = capture_video()
        except (CaptureError, RuntimeError) as exc:
            xbmc.log("Kodi X-Ray: {}".format(exc), xbmc.LOGWARNING)
            self._set_state("unavailable", active=False, count=0)
            self._notify("Couldn\u2019t capture the frame", warning=True)
            return
        media = current_media(include_file=False)
        if not media:
            return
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
        self._notify("Analysing faces…", duration=1000)
        self._set_state("analyzing", active=False, count=0)
        self._spawn("xray", self.generation, "/api/v1/xray/frame", payload)

    def open_person_page(self):
        """Second X-Ray key press: pick someone on screen or the director/writer
        and open their page in POV (TMDb id when known, otherwise by name)."""
        entries = []
        for person in self.last_people:
            actor = person.get("actor", {})
            roles = " / ".join(person.get("roles", [])) or "Actor"
            entries.append(("{} — {}".format(actor.get("name", ""), roles), actor.get("id"), actor.get("name", "")))
        crew = sorted(self.last_crew, key=lambda m: m.get("job") != "Director")
        for member in crew:
            job = "Director" if member.get("job") == "Director" else "Writer"
            entries.append(("{} — {}".format(member.get("name", ""), job), member.get("id"), member.get("name", "")))
        if not entries:
            return
        if len(entries) == 1:
            chosen = entries[0]
        else:
            index = xbmcgui.Dialog().select("X-RAY", [entry[0] for entry in entries])
            if index < 0:
                return
            chosen = entries[index]
        _label, person_id, name = chosen
        self.open_person(person_id, name)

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
            self._notify("POV isn’t installed: change “Person page” in the settings", warning=True)
            return
        xbmc.executebuiltin(
            "RunPlugin(plugin://plugin.video.pov/?{})".format(urllib.parse.urlencode(params))
        )

    def _missing(self, addon_id, label):
        if xbmc.getCondVisibility("System.HasAddon({})".format(addon_id)):
            return False
        self._notify("{} isn’t installed: change “Person page” in the settings".format(label), warning=True)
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
        if not (person_id and str(person_id).startswith("tmdb:")):
            self._notify("No TMDb id for {}".format(name), warning=True)
            return
        params = {"info": "stars_in_both", "tmdb_type": "person", "tmdb_id": str(person_id)[5:]}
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
                    raise ApiError("API token is not configured")
                # Session start looks up TMDb credits and aliases (several
                # seconds on a new title); the pause request itself is fast.
                timeout = max(settings["timeout"], 30) if kind == "session" else settings["timeout"]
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
                self.results.put((kind, generation, None, str(exc)))

        threading.Thread(target=work, name="kodi-xray-{}".format(kind), daemon=True).start()

    @staticmethod
    def _add_portraits(api, result, cache_max=100):
        portrait_dir = xbmcvfs.translatePath("special://profile/addon_data/script.kodi.xray/portraits")
        os.makedirs(portrait_dir, exist_ok=True)
        for person in result.get("people", []):
            actor_id = person.get("actor", {}).get("id")
            if not actor_id:
                continue
            name = hashlib.sha256(actor_id.encode("utf-8")).hexdigest() + ".jpg"
            target = os.path.join(portrait_dir, name)
            try:
                if os.path.isfile(target):
                    os.utime(target)  # mark as recently used
                else:
                    api.download_portrait(actor_id, target)
                person["portrait"] = target
            except (ApiError, OSError):
                continue
        prune_portraits(portrait_dir, cache_max)

    def _show(self, result):
        self.close_overlay()
        people = result.get("people", [])
        crew = result.get("crew", []) if self._bool_setting("show_crew", True) else []
        result["crew"] = crew
        if not people and not crew and not result.get("unknown_faces"):
            self._set_state("ready", active=False, count=0)
            return
        self.overlay = create_overlay(result, load_adapter(), self.settings())
        self.overlay.show()
        media_key = result.get("media_key", "")
        self.overlay.activate(self.open_person, self._overlay_closed,
                              (lambda: self._load_cast(media_key)) if media_key else None)
        self.last_people = people
        self.last_crew = crew
        self._set_state("ready", active=True, count=len(people))
        HOME.setProperty("XRay.MediaKey", result.get("media_key", ""))

    def _load_cast(self, media_key):
        """Whole cast for the All cast view (fetched on demand, cached per title)."""
        cache = self.__dict__.setdefault("_cast_cache", {})
        if media_key not in cache:
            settings = self.settings()
            api = XRayApi(settings["backend_url"], settings["api_token"], settings["timeout"])
            cache.clear()
            cache[media_key] = api.get(
                "/api/v1/media/{}/cast".format(urllib.parse.quote(media_key, safe=""))
            ).get("cast", [])
        return cache[media_key]

    def _overlay_closed(self, overlay):
        # Back/OK on the panel closes it from Kodi's input thread.
        if self.overlay is overlay:
            self.overlay = None
            self.last_people = []
            self.last_crew = []
            self._set_state("ready", active=False, count=0)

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
        HOME.setProperty("XRay.State", state)
        HOME.setProperty("XRay.Active", "true" if active else "false")
        HOME.setProperty("XRay.Count", str(count))
        if not active:
            HOME.clearProperty("XRay.MediaKey")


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

    def progress(percent):
        dialog.update(percent, "Downloading the face engine\u2026")
        return dialog.iscanceled()

    HOME.setProperty("XRay.Downloading", "true")
    try:
        state, message = download_engine(progress, force=force)
    finally:
        HOME.clearProperty("XRay.Downloading")
        dialog.close()
    if state == "installed":
        HOME.setProperty("XRay.RestartEngine", "true")  # picked up by the service
        xbmcgui.Dialog().notification("Kodi X-Ray", message, xbmcgui.NOTIFICATION_INFO, 4000)
    elif state == "current":
        xbmcgui.Dialog().ok("Kodi X-Ray", message)
    else:
        xbmcgui.Dialog().ok("Kodi X-Ray", message)
    return message if state == "error" else None


class XRayMonitor(xbmc.Monitor):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller

    def onSettingsChanged(self):
        # Engine mode, path, port or TMDb key may have changed.
        self.controller.start_engine()


def migrate_settings(addon):
    """0.8.x: Panel layout/theme became Panel style; face boxes became Face outlines."""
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
    try:
        # In internal mode the engine thread starts the session once it answers.
        if active_video_player_id() is not None and controller.engine_mode() != "internal":
            controller.session_start()
            if xbmc.getCondVisibility("Player.Paused"):
                controller.pause()
        while not monitor.abortRequested():
            controller.tick()
            if monitor.waitForAbort(0.1):
                break
    finally:
        controller.close_overlay()
        ENGINE.stop()
        HOME.clearProperty("XRay.Service")
        HOME.setProperty("XRay.Active", "false")
        HOME.setProperty("XRay.Count", "0")


def run_manual():
    if HOME.getProperty("XRay.Service") == "true":
        HOME.setProperty("XRay.Manual", "true")
        return
    controller = Controller()
    controller.pause(manual=True)
    monitor = xbmc.Monitor()
    deadline = time.monotonic() + controller.settings()["timeout"] + 2
    while time.monotonic() < deadline and not monitor.abortRequested():
        controller.tick()
        if controller.overlay:
            while xbmc.getCondVisibility("Player.Paused") and not monitor.waitForAbort(0.1):
                controller.tick()
            break
        monitor.waitForAbort(0.1)
    controller.close_overlay()
