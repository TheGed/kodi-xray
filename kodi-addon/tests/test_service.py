"""Service logic without Kodi: engine restarts and back-off, requests and redirects,
service shutdown and the panel key texts (Kodi modules are stubbed)."""
import importlib
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from xml.etree import ElementTree

import pytest

ADDON = Path(__file__).parents[1] / "script.kodi.xray"


class Window:
    def __init__(self, *_):
        self.props = {}

    def getProperty(self, name):
        return self.props.get(name, "")

    def setProperty(self, name, value):
        self.props[name] = value

    def clearProperty(self, name):
        self.props.pop(name, None)


class Kodi:
    """What the stubs saw: toasts, and the conditions that are true."""

    def __init__(self):
        self.toasts = []  # Kodi's own toasts: X-Ray never shows one (1.0.7)
        self.oks = []
        self.true = {"Player.Paused"}
        self.settings = {"engine_mode": "internal", "engine_port": "8789"}
        self.aborting = False


@pytest.fixture
def kodi(monkeypatch, tmp_path):
    state = Kodi()
    xbmc = ModuleType("xbmc")
    xbmc.log = lambda *a, **k: None
    xbmc.LOGDEBUG = xbmc.LOGWARNING = xbmc.LOGINFO = 0
    xbmc.getCondVisibility = lambda condition: condition in state.true
    xbmc.getInfoLabel = lambda *_: ""
    xbmc.executebuiltin = lambda *_: None
    xbmc.executeJSONRPC = lambda *_: "{}"

    class Monitor:
        def abortRequested(self):
            return state.aborting

        def waitForAbort(self, _seconds=0):
            return state.aborting

    class Player:
        def pause(self):
            pass

    xbmc.Monitor, xbmc.Player = Monitor, Player
    xbmcgui = ModuleType("xbmcgui")
    xbmcgui.Window = Window
    xbmcgui.WindowDialog = xbmcgui.WindowXMLDialog = object
    xbmcgui.NOTIFICATION_WARNING, xbmcgui.NOTIFICATION_INFO = "warning", "info"

    class Dialog:
        def notification(self, _heading, message, *_args):
            state.toasts.append(message)

    xbmcgui.Dialog = Dialog
    Dialog.ok = lambda self, _heading, message, *_a: state.oks.append(message)
    xbmcaddon = ModuleType("xbmcaddon")

    class Addon:
        def __init__(self, *_):
            pass

        def getSetting(self, name):
            return state.settings.get(name, "")

        def setSetting(self, name, value):
            state.settings[name] = value

        def getAddonInfo(self, _):
            return str(ADDON)

    xbmcaddon.Addon = Addon
    xbmcvfs = ModuleType("xbmcvfs")
    xbmcvfs.translatePath = lambda _path: str(tmp_path)
    for name, module in (("xbmc", xbmc), ("xbmcgui", xbmcgui), ("xbmcaddon", xbmcaddon), ("xbmcvfs", xbmcvfs)):
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.syspath_prepend(str(ADDON))
    for name in [n for n in sys.modules if n.startswith("resources")]:
        monkeypatch.delitem(sys.modules, name)
    # Tests that exercise playback supply a synthetic device grant independently of
    # legacy Settings. Real grant selection and rejection have separate tests.
    profiles = importlib.import_module("resources.lib.server_profiles")
    lookup = profiles.credential_for
    monkeypatch.setattr(profiles, "credential_for", lambda addon:
                        state.settings["linked_key"] if "linked_key" in state.settings else lookup(addon))
    return state


class FakeEngine:
    url, token, process = "http://127.0.0.1:8789", "t", None

    def __init__(self):
        self.starts = 0
        self.stops = 0
        self.serial = 0
        self.port = None
        self.error = None
        self.alive = True

    def start(self, _path, port, _tmdb):
        self.serial += 1  # as Engine.start
        self.starts += 1
        self.port = port
        if isinstance(self.error, BaseException):
            raise self.error
        return self.error

    def running(self):
        return self.alive

    def wait_ready(self, **_):
        return True

    def stop(self, *_, **__):
        self.stops += 1


@pytest.fixture
def service(kodi, monkeypatch):
    controller = importlib.import_module("resources.lib.controller")
    engine = FakeEngine()
    monkeypatch.setattr(controller, "ENGINE", engine)
    monkeypatch.setattr(controller, "internal_usable", lambda *_: True)
    monkeypatch.setattr(controller, "active_video_player_id", lambda: None)
    c = controller.Controller()
    c._thread = lambda target, name: None  # engine readiness is fed by hand below
    c.requests = 0

    def request_scene():
        c.requests += 1

    c._request_scene = request_scene
    c.engine = engine
    c.api = importlib.import_module("resources.lib.api")
    c.home = controller.HOME
    c.toasts = c.told  # what X-Ray said, on its own panel (Kodi toasts: kodi.toasts, always empty)
    return c


def test_match_details_settings_order_and_defaults():
    settings = ElementTree.parse(ADDON / "resources" / "settings.xml")
    group = settings.find(".//setting[@id='show_score']/..")
    assert [setting.get("id") for setting in group][:3] == [
        "show_score", "match_details_show", "match_score",
    ]
    master, show, score = list(group)[:3]
    assert [setting.findtext("default") for setting in (master, show, score)] == ["true", "both", "percentage"]
    assert [option.text for option in show.findall("./constraints/options/option")] == ["both", "score", "labels"]
    assert [option.text for option in score.findall("./constraints/options/option")] == ["percentage", "statistics"]


@pytest.mark.parametrize("profile, expected", [
    ({}, (True, "both", "percentage")),
    ({"show_score": "false", "match_score": "statistics"}, (False, "both", "statistics")),
    ({"match_score": "hidden"}, (True, "both", "hidden")),
    ({"match_details_show": "score", "match_score": "statistics"}, (True, "score", "statistics")),
    ({"match_details_show": "labels"}, (True, "labels", "percentage")),
])
def test_match_details_settings_read_profile(service, kodi, profile, expected):
    kodi.settings.update(profile)
    settings = service.settings()
    assert (settings["show_score"], settings["match_details_show"], settings["match_score"]) == expected


def test_portrait_setting_uses_xml_default_when_unset(service, kodi):
    settings = ElementTree.parse(ADDON / "resources" / "settings.xml")
    default = settings.findtext(".//setting[@id='show_portrait']/default") == "true"
    assert service.settings()["show_portrait"] is default
    kodi.settings["show_portrait"] = "false"
    assert service.settings()["show_portrait"] is False


def feed(c, *results):
    for result in results:
        c.results.put(result)
    c.tick()


def cool_down_over(c):
    c.engine_restarted_at = time.monotonic() - 100  # past the 20 s guard between restarts


def ready(c, ok=True):
    """The engine thread's answer about the current start."""
    return ("engine", c.engine.serial, ok, None)


def ping(c, result):
    return ("ping", c.engine.serial, result, None)


# -- 1. a failed X-Ray request restarts the engine once, and only when it is gone --

def test_lost_engine_is_restarted_and_the_request_retried_once(service):
    c, api = service, service.api
    c.generation = 5
    cool_down_over(c)
    feed(c, ("xray", 5, None, api.ApiError("refused", refused=True)))
    assert c.engine.starts == 1 and c.retry_pending
    assert c._last_step == "Restarting the Internal engine…" and c.toasts == []  # a step on the dock, not a message
    feed(c, ready(c))
    assert c.requests == 1  # the retry
    cool_down_over(c)
    feed(c, ("xray", 5, None, api.ApiError("refused", refused=True)))
    assert c.engine.starts == 1  # not a second time for the same request
    assert c.toasts[-1] == "Face analysis failed"
    assert c.retry_generation == 5
    feed(c, ready(c))  # a later restart does not repeat the request
    assert c.requests == 1


def test_timeout_does_not_restart_a_busy_engine_but_401_does(service):
    c, api = service, service.api
    c.generation = 1
    cool_down_over(c)
    feed(c, ("xray", 1, None, api.ApiError("backend unavailable: timed out")))
    assert c.engine.starts == 0 and c.toasts[-1] == "Face analysis failed"
    c.generation = 2
    feed(c, ("xray", 2, None, api.ApiError("backend returned 401: bad token", status=401)))
    assert c.engine.starts == 1


def test_external_server_errors_never_restart_the_engine(service, kodi):
    c, api = service, service.api
    kodi.settings["engine_mode"] = "external"
    c.generation = 1
    cool_down_over(c)
    feed(c, ("xray", 1, None, api.ApiError("refused", refused=True)))
    assert c.engine.starts == 0


# -- 3. a restart that fails says so --------------------------------------------

@pytest.mark.parametrize("asset, message", [
    ("xray-engine-linux-x86_64.tar.gz", "Internal engine not installed: open Kodi X-Ray to get it"),
    (None, "Engine not available: see Settings"),  # no build for this device
])
def test_failed_restart_reports_the_engine_error(service, kodi, monkeypatch, asset, message):
    c, api = service, service.api
    monkeypatch.setattr(sys.modules["resources.lib.controller"], "engine_asset", lambda: asset)
    c.engine.error = "X-Ray engine not found: /nowhere"
    c.generation = 1
    cool_down_over(c)
    feed(c, ("xray", 1, None, api.ApiError("refused", refused=True)))
    assert c.engine.starts == 1 and not c.retry_pending
    assert c.home.getProperty("XRay.State") == "unavailable"
    assert c.toasts == [message]


# -- pressed while the engine is still starting: wait, then retry ---------------

def test_press_while_the_engine_starts_is_retried_once_it_answers(service):
    c, api = service, service.api
    assert c.start_engine() is True  # Kodi just started: the engine is loading
    c.generation = 3
    c._set_state("analyzing", active=False, count=0)
    feed(c, ("xray", 3, None, api.ApiError("refused", refused=True)))
    assert c.engine.starts == 1 and c.retry_pending and c.retry_generation == 3
    assert c._last_step == "Starting the Internal engine…" and c.toasts == []
    assert c.home.getProperty("XRay.State") == "analyzing"
    c.generation = 4  # a second press while it still starts
    feed(c, ("xray", 4, None, api.ApiError("backend returned 401", status=401)))
    assert c.engine.starts == 1 and c.retry_generation == 4
    assert "Face analysis failed" not in c.toasts
    feed(c, ready(c))
    assert c.requests == 1 and not c.retry_pending and not c.engine_starting


def test_press_while_starting_ends_with_the_real_failure(service):
    c, api = service, service.api
    c.start_engine()
    c._engine_failed("earlier failure")  # the run's toast was already shown
    c.generation = 1
    feed(c, ("xray", 1, None, api.ApiError("refused", refused=True)))
    feed(c, ready(c, False))
    assert c.requests == 0
    assert c.toasts[-1] == "Internal engine didn\u2019t start. Details: engine.log in the add-on data folder."
    assert c.home.getProperty("XRay.State") == "unavailable"


# -- 2. back-off: two failures in a row stop automatic restarts -----------------

def test_engine_that_keeps_failing_is_left_alone_after_two_failures(service, kodi):
    c = service
    assert c.start_engine() is True and c.engine.starts == 1
    feed(c, ready(c, False))  # never became ready
    cool_down_over(c)
    feed(c, ping(c, "down"))  # second failure: no restart
    assert c.engine.starts == 1 and c.engine_failures == 2
    cool_down_over(c)
    c.next_ping = 0
    c._ping_engine()
    feed(c, ping(c, "down"))
    assert c.engine.starts == 1
    assert len(c.toasts) == 1  # one toast for the whole run


def test_crashing_engine_gets_one_restart_then_stops(service):
    c = service
    c.start_engine()
    feed(c, ready(c))
    cool_down_over(c)
    feed(c, ping(c, "down"))  # died: restarted
    assert c.engine.starts == 2
    feed(c, ready(c, False))  # and never came back
    cool_down_over(c)
    feed(c, ping(c, "down"))
    assert c.engine.starts == 2 and len(c.toasts) == 1


def test_new_engine_settings_or_using_xray_allow_another_attempt(service, kodi, monkeypatch):
    c = service
    c.start_engine()
    feed(c, ready(c, False), ping(c, "down"))
    assert c.engine_failures == 2
    kodi.settings["engine_port"] = "8790"
    c.start_engine()  # settings changed
    assert c.engine.starts == 2 and c.engine_failures == 0
    feed(c, ready(c, False), ping(c, "down"))
    assert c.engine_failures == 2
    kodi.true |= {"VideoPlayer.IsFullscreen"}
    c._capture_and_send = c._open_analysing = lambda *_: None
    c.screen_mode = lambda: True
    monkeypatch.setattr(sys.modules["resources.lib.controller"], "active_video_player_id", lambda: 1)
    c.manual_trigger()
    assert c.engine_failures == 0
    cool_down_over(c)
    feed(c, ping(c, "down"))
    assert c.engine.starts == 3


def test_healthy_ping_clears_the_failure_count(service):
    c = service
    c.start_engine()
    feed(c, ready(c, False))
    feed(c, ping(c, "ok"))
    assert c.engine_failures == 0


def test_results_about_an_earlier_start_are_ignored(service, kodi):
    c = service
    c.start_engine()
    old = c.engine.serial
    kodi.settings["engine_port"] = "8790"
    c.start_engine()  # started again while the first one was loading
    assert c.engine.serial == old + 1 and c.engine_starting
    feed(c, ("engine", old, False, None), ("ping", old, "down", None))
    assert c.engine_starting and c.engine_failures == 0 and not c.toasts
    assert c.engine.starts == 2
    feed(c, ready(c))
    assert not c.engine_starting


def test_every_engine_start_gets_a_new_serial(kodi, monkeypatch):
    engine = importlib.import_module("resources.lib.engine")
    monkeypatch.setattr(engine, "internal_supported", lambda: True)
    e = engine.Engine()
    assert e.start("/nowhere/xray-engine", 8789, "") and e.serial == 1
    e.start("/nowhere/xray-engine", 8789, "")
    assert e.serial == 2


def test_busy_ping_is_not_a_failure(service):
    c = service
    c.start_engine()
    feed(c, ready(c, False))  # one failure so far
    toasts = list(c.toasts)
    cool_down_over(c)
    feed(c, ping(c, "busy"))
    assert c.engine_failures == 1 and c.engine.starts == 1 and c.toasts == toasts


def test_engine_is_stopped_when_restarts_give_up(service):
    c = service
    c.start_engine()
    feed(c, ready(c, False))
    assert c.engine.stops == 0
    cool_down_over(c)
    feed(c, ping(c, "down"))
    assert c.engine_failures == 2 and c.engine.stops == 1


def test_saved_settings_do_not_restart_a_dead_engine(service, kodi):
    c = service
    c.start_engine()
    feed(c, ready(c, False), ping(c, "down"))  # backing off
    c.engine.alive = False
    kodi.settings["panel_style"] = "faces"
    assert c.start_engine() is False and c.engine.starts == 1
    kodi.settings["engine_port"] = "8790"
    assert c.start_engine() is True and c.engine.starts == 2


def test_bad_port_and_start_errors_do_not_end_the_service(service, kodi):
    c = service
    kodi.settings["engine_port"] = "eighty"
    assert c.start_engine() is True and c.engine.port == 8789
    c.engine.error = OSError("engine.log: permission denied")
    c.home.setProperty("XRay.RestartEngine", "true")
    c.tick()  # does not raise
    assert c.engine.starts == 2 and not c.engine_starting


# -- check(): ok, busy, or down (stale/dead), also on engines without /api/v1/ping --

@pytest.fixture
def engine_server():
    state = {"old": False, "delay": 0.0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            time.sleep(state["delay"])
            ours = self.headers.get("Authorization") == "Bearer good"
            if self.path == "/api/v1/ping" and not state["old"]:
                status = 200 if ours else 401
            elif self.path == "/api/v1/media/__ping__/cast" and state["old"]:
                status = 404 if ours else 401  # auth runs before the lookup
            else:
                status = 404
            body = b"{}"
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    state["port"] = httpd.server_address[1]
    yield state
    httpd.shutdown()
    httpd.server_close()


class Process:
    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code


@pytest.mark.parametrize("old", [False, True])
def test_check_outcomes(kodi, engine_server, old):
    engine = importlib.import_module("resources.lib.engine")
    engine_server["old"] = old
    e = engine.Engine()
    e.port = engine_server["port"]
    assert e.check(token="good", process=Process()) == "ok"
    assert e.check(token="other", process=Process()) == "down"  # a stale engine holds the port
    assert e.check(token="good", process=Process(1)) == "down"  # our process exited
    engine_server["delay"] = 0.6
    assert e.check(timeout=0.2, token="good", process=Process()) == "busy"


def test_wait_ready_uses_the_start_it_was_given(kodi, engine_server):
    engine = importlib.import_module("resources.lib.engine")
    e = engine.Engine()
    e.port = engine_server["port"]
    e.process, e.token = Process(), "replaced"  # a newer start
    assert e.wait_ready(timeout=2, process=Process(), token="good") is True
    assert e.wait_ready(timeout=2, process=Process(0), token="good") is False


# -- shutdown: fixed order, and the trace watchdog is always disarmed ------------

@pytest.mark.parametrize("fail", [None, "panel", "join", "stop", "log"])
def test_shutdown_order_and_trace_disarm(service, monkeypatch, fail):
    controller = sys.modules["resources.lib.controller"]
    c, calls = service, []

    def step(name):
        def run(*_, **__):
            calls.append(name)
            if name == fail:
                raise SystemExit
        return run

    class Thread:
        join = staticmethod(step("join"))

    def log(text, *_):
        if "stop" in text:
            calls.append("log")
            if fail == "log":
                raise SystemExit

    c.engine.terminate, c.engine.stop = step("terminate"), step("stop")
    c.close_overlay = step("panel")
    c.workers = {Thread()}
    monkeypatch.setattr(controller, "close_all", step("close_all"))
    monkeypatch.setattr(controller, "end_download", step("download"))
    monkeypatch.setattr(controller.FILES, "stop", step("files"))
    monkeypatch.setattr(controller, "_arm_shutdown_trace", lambda: calls.append("arm") or "trace")
    monkeypatch.setattr(controller, "_disarm_shutdown_trace", lambda handle: calls.append(("disarm", handle)))
    monkeypatch.setattr(controller.xbmc, "log", log)
    controller._shutdown(c)
    assert [x for x in calls if x != "log"] == [
        "arm", "panel", "terminate", "files", "close_all", "download", "join", "stop", ("disarm", "trace")]
    assert calls.count("log") == 7  # panel, keys, engine, files, requests, download, done
    assert controller.HOME is None and controller.STOP.is_set()
    c._set_state("ready", active=False, count=0)  # a late panel callback: no error


# -- 4. requests and shutdown ---------------------------------------------------

class Connection:
    def __init__(self, sock=None):
        self.sock = sock
        self.closed = False

    def close(self):
        self.closed = True


class BrokenSocket:
    def shutdown(self, _how):
        raise AttributeError("closed meanwhile")


def test_close_all_handles_a_connection_that_is_still_connecting(kodi):
    api = importlib.import_module("resources.lib.api")
    connecting, broken = Connection(None), Connection(BrokenSocket())
    api._OPEN.update({connecting, broken})
    api.close_all()
    assert connecting.closed and broken.closed and not api._OPEN
    with pytest.raises(api.ApiError, match="stopping"):
        api.XRayApi("http://127.0.0.1:9", "t", 1).get("/x")  # nothing runs after close_all


@pytest.mark.parametrize("url", ["http://127.0.0.1:port/", "ftp://host/", "http://[::1/", "nonsense"])
def test_bad_server_address_is_an_api_error(kodi, url):
    api = importlib.import_module("resources.lib.api")
    with pytest.raises(api.ApiError, match="invalid server address"):
        api.XRayApi(url, "t", 1).get("/x")


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _answer(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8") if length else ""
            routes = {"/307": (307, "/end"), "/302": (302, "/end"), "/303": (303, "/end"),
                      "/loop": (301, "/loop"), "/away": (302, "http://elsewhere.invalid/end"),
                      "/chain": (308, "/302")}
            if self.path in routes:
                status, location = routes[self.path]
                self.send_response(status)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            data = json.dumps({"method": self.command, "body": body, "path": self.path,
                               "auth": self.headers.get("Authorization")}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _answer

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield "http://127.0.0.1:{}".format(httpd.server_address[1])
    httpd.shutdown()
    httpd.server_close()


@pytest.mark.parametrize("path", ["/307", "/302", "/chain"])
def test_redirects_on_the_same_server_keep_method_and_body(kodi, server, path):
    api = importlib.import_module("resources.lib.api")
    result = api.XRayApi(server, "t", 5).post(path, {"a": 1})
    assert result == {"method": "POST", "body": '{"a": 1}', "path": "/end", "auth": "Bearer t"}


def test_303_redirect_becomes_a_get(kodi, server):
    api = importlib.import_module("resources.lib.api")
    assert api.XRayApi(server, "t", 5).post("/303", {"a": 1})["method"] == "GET"


@pytest.mark.parametrize("path, message", [("/loop", "too many redirects"), ("/away", "another server")])
def test_redirect_loops_and_other_servers_are_refused(kodi, server, path, message):
    api = importlib.import_module("resources.lib.api")
    with pytest.raises(api.ApiError, match=message):
        api.XRayApi(server, "t", 5).get(path)


def test_same_server_rule(kodi):
    api = importlib.import_module("resources.lib.api")
    assert api._same_server("http://nas:8789/a", "https://nas/b")
    assert api._same_server("http://nas/a", "http://NAS:80/b")
    assert not api._same_server("https://nas/a", "http://nas/b")
    assert not api._same_server("http://nas:8789/a", "http://nas:8790/b")
    assert not api._same_server("http://nas/a", "http://other/b")


# -- 5. a hand-set engine path has an unknown version ---------------------------

def test_engine_version_is_unknown_for_a_hand_set_path(kodi, monkeypatch):
    engine = importlib.import_module("resources.lib.engine")
    monkeypatch.setattr(engine, "installed_version", lambda: "engine-v6")
    assert engine.engine_version_number() == 6
    assert engine.engine_version_number("/opt/old/xray-engine") == 0


def test_hand_set_engine_is_not_given_idle_exit(kodi, monkeypatch, tmp_path):
    engine = importlib.import_module("resources.lib.engine")
    binary = tmp_path / "xray-engine"
    binary.write_text("")
    started = {}

    class Popen:
        pid = 4242

        def __init__(self, args, **_):
            started["args"] = args

    monkeypatch.setattr(engine, "installed_version", lambda: "engine-v6")
    monkeypatch.setattr(engine, "internal_supported", lambda: True)
    monkeypatch.setattr(engine, "kill_stale_engines", lambda *_: None)
    monkeypatch.setattr(engine, "wait_port_free", lambda *_: True)
    monkeypatch.setattr(engine.subprocess, "Popen", Popen)
    instance = engine.Engine()
    assert instance.start(str(binary), 8789, "") is None
    assert "--idle-exit" not in started["args"] and "--parent-pid" in started["args"]
    assert instance.version == 0  # engine-v29 features (the raw frame) are never assumed for it


# -- 6. waits end at once when Kodi shuts down ----------------------------------

def test_waits_end_at_once_on_kodi_abort(kodi):
    engine = importlib.import_module("resources.lib.engine")
    kodi.aborting = True
    begun = time.monotonic()
    assert engine.stop_wait(5) is True
    assert time.monotonic() - begun < 1


# -- 9. panel key texts ---------------------------------------------------------

@pytest.fixture
def keymap(kodi):
    return importlib.import_module("resources.lib.keymap")


def test_score_key_texts(keymap):
    assert keymap.panel_key_label("score", "F7") == "F7"
    assert keymap.panel_key_label("score") == "Panel button only"
    assert keymap.panel_key_reset_choice("score") == "No key (use the panel button)"


def test_style_key_texts(keymap):
    assert keymap.panel_key_label("style", "F7") == "F7 (+ Menu)"
    assert keymap.panel_key_label("style") == "Menu"
    assert keymap.panel_key_reset_choice("style") == "Default keys only (Menu)"


def test_mouse_move_is_not_a_blocked_key(keymap):
    assert 107 not in keymap.KODI_ACTIONS
    assert keymap.panel_key_problem("score", 0xF096, 107) is None


@pytest.mark.parametrize("which", ["style", "score"])
def test_the_panels_own_keys_are_not_taken_as_an_extra_key(keymap, monkeypatch, which):
    """F1-F4 and the colour buttons keep their panel action: as the extra key they did something else."""
    monkeypatch.setattr(keymap, "current_key", lambda: None)
    for code, action in ((0xF090, 0), (0xF091, 0), (0xF092, 0), (0xF093, 0), (0, 215), (0, 218)):
        assert "already moves, opens or closes the panel" in keymap.panel_key_problem(which, code, action)
    assert keymap.panel_key_problem(which, 0xF094, 0) is None  # F5


def test_stored_names_are_refreshed(keymap, kodi):
    kodi.settings.update({"score_button": str(0xF096), "score_button_name": "F7 (+ Panel button only)",
                          "style_button": "", "style_button_name": "Menu / FF"})
    keymap.sync_panel_key_names()
    assert kodi.settings["score_button_name"] == "F7"
    assert kodi.settings["style_button_name"] == "Menu"
