"""Engine start/update edge cases, actionable error toasts, session warnings and
the quiet paths that must never open a modal dialog (Kodi modules are stubbed)."""
import importlib
import io
import json
import os
import runpy
import time
import sys
import threading
import tarfile
import types
import urllib.parse
import zlib
from pathlib import Path
from xml.etree import ElementTree

import pytest

from test_service import cool_down_over, feed, kodi, ready, service  # noqa: F401  (fixtures)


class AnalysingPanel:
    """The panel from the X-Ray press until the answer, without Kodi."""
    def __init__(self, result):
        self.result, self.closed, self.cancelled = result, False, False
        self.view = "analysing" if result.get("analysing") else ("loading" if result.get("loading") else "strip")
        self.progress, self.on_closed, self.notices, self.show_now = [], None, [], False
        self.motion = self
        self.pending = None

    def replace(self, window, pending):
        assert self is window and not self.closed
        self.pending = pending

    def show(self):
        pass

    def activate(self, _select, on_closed, *_args, **_kwargs):
        self.on_closed = on_closed

    def set_progress(self, fraction):
        self.progress.append(fraction)

    def set_status(self, text):
        self.result["analysing"]["text"] = text
        return True

    def show_problem(self, message, advice=None):
        self.result["analysing"].update(error=message, advice=advice)
        return True

    def set_show_now(self, on):
        self.show_now = on

    def set_crew(self, crew):
        changed = crew != self.result.get("crew")
        self.result["crew"] = crew
        return changed

    def notice(self, text, seconds=4.0):
        self.notices.append(text)
        return True

    def show_result(self, result, *_args, **_kwargs):
        self.result, self.view = result, "strip"
        self.partial = _kwargs.get("partial", False)
        self.fraction = _kwargs.get("progress")
        return True

    def set_partial_progress(self, fraction):
        assert self.partial and not self.closed
        self.fraction = fraction

    def refresh_result(self, result, partial=False, progress=None):
        self.partial, self.fraction = partial, progress
        self.result = result
        return True

    def close(self):
        if not self.closed:
            self.closed = True
            if self.on_closed:
                self.on_closed(self)


class _PanelAdapter:
    @staticmethod
    def visibility_condition():
        return "Player.Paused"


@pytest.fixture
def panels(monkeypatch):
    module = sys.modules["resources.lib.controller"]
    made = []
    monkeypatch.setattr(module, "create_overlay", lambda result, *_: made.append(AnalysingPanel(result)) or made[-1])
    monkeypatch.setattr(module, "load_adapter", lambda: _PanelAdapter())
    return made


@pytest.fixture
def controller(service, panels):
    return sys.modules["resources.lib.controller"]


# -- 1. a failed start after a settings change never leaves "Engine starting…" --

def test_failed_restart_after_settings_change_clears_engine_starting(service, kodi):
    c = service
    assert c.start_engine() is True and c.engine_starting
    kodi.settings["engine_port"] = "8790"
    c.engine.error = "X-Ray engine failed to start: port"
    assert c.start_engine() is False
    assert not c.engine_starting


# -- 4. internal mode only where an engine can run ------------------------------

def test_internal_usable_needs_an_engine_a_path_or_a_build(kodi, monkeypatch, tmp_path):
    engine = importlib.import_module("resources.lib.engine")
    monkeypatch.setattr(engine, "platform_key", lambda: "windows")
    monkeypatch.setattr(engine, "engine_asset", lambda: None)
    assert not engine.internal_usable("")
    assert engine.internal_usable("C:/engine/xray-engine.exe")
    binary = tmp_path / "engine" / "xray-engine" / "xray-engine.exe"
    binary.parent.mkdir(parents=True)
    binary.write_text("")
    assert engine.internal_usable("")
    monkeypatch.setattr(engine, "platform_key", lambda: "other")
    assert not engine.internal_usable("/x")


@pytest.mark.parametrize("platform_name, machine, asset", [
    ("linux", "x86_64", "xray-engine-linux-x86_64.tar.gz"),
    ("windows", "AMD64", "xray-engine-windows-x86_64.tar.gz"),
    ("windows", "ARM64", None),
    ("linux", "aarch64", "xray-engine-linux-aarch64.tar.gz"),
    ("linux", "armv7l", None),
    ("android", "x86_64", None),
    ("macos", "x86_64", None),
])
def test_engine_build_per_device(kodi, monkeypatch, platform_name, machine, asset):
    import platform

    engine = importlib.import_module("resources.lib.engine")
    monkeypatch.setattr(engine, "platform_key", lambda: platform_name)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    assert engine.engine_asset() == asset


# -- the Internal engine on Android ---------------------------------------------

@pytest.fixture
def android(kodi, monkeypatch):
    import platform

    engine = importlib.import_module("resources.lib.engine")
    monkeypatch.setattr(engine, "platform_key", lambda: "android")
    monkeypatch.setattr(engine, "android_api", lambda: 34)
    monkeypatch.setattr(platform, "machine", lambda: "aarch64")
    monkeypatch.setattr(engine.sys, "maxsize", 2 ** 63 - 1)
    return engine


@pytest.mark.parametrize("bits, machine, api, asset", [
    (64, "aarch64", 34, "xray-engine-android-arm64.tar.gz"),
    (32, "aarch64", 31, "xray-engine-android-armv7.tar.gz"),  # a 32-bit Kodi on a 64-bit kernel
    (32, "armv8l", 31, "xray-engine-android-armv7.tar.gz"),
    (32, "armv7l", 0, "xray-engine-android-armv7.tar.gz"),  # the level could not be read
    (64, "aarch64", 23, None),
    (64, "x86_64", 34, None),
])
def test_android_engine_build_follows_kodi_not_the_kernel(android, monkeypatch, bits, machine, api, asset):
    import platform

    monkeypatch.setattr(android.sys, "maxsize", 2 ** (bits - 1) - 1)
    monkeypatch.setattr(android, "android_api", lambda: api)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    assert android.engine_asset() == asset


@pytest.mark.parametrize("place", ["cache", "files"])  # Kodi 21, Kodi 22
def test_android_engine_lives_in_kodis_private_folder(android, monkeypatch, place):
    translate = android.xbmcvfs.translatePath
    monkeypatch.setattr(android.xbmcvfs, "translatePath", lambda path: (
        "/data/user/0/org.xbmc.kodi/" + place + "/apk/assets/" if path == "special://xbmc/" else translate(path)))
    assert android.engine_home() == "/data/user/0/org.xbmc.kodi/no_backup/kodi-xray"
    maintenance = importlib.import_module("resources.lib.maintenance")
    assert maintenance.paths("remove_engine") == [os.path.join(android.engine_home(), "engine")]
    assert os.path.join(android.engine_home(), "engine-data") in maintenance.paths("clear_data")


@pytest.mark.parametrize("bits, api, start", [
    (64, 34, ["/system/bin/linker64"]), (32, 31, ["/system/bin/linker"]), (64, 0, ["/system/bin/linker64"]),
    (64, 28, []),  # before Android 10 a program runs from the app's own folder
])
def test_android_starts_the_engine_through_the_systems_linker(android, monkeypatch, bits, api, start):
    monkeypatch.setattr(android.sys, "maxsize", 2 ** (bits - 1) - 1)
    monkeypatch.setattr(android, "android_api", lambda: api)
    command, extra = android.launch_command("/data/x/xray-engine")
    assert command == start + ["/data/x/xray-engine"]
    assert extra["LD_LIBRARY_PATH"].replace("\\", "/") == "/data/x/_internal/lib"


def test_an_engine_started_by_the_linker_is_recognised(android, monkeypatch):

    lines = {"/proc/7/cmdline": b"/system/bin/linker64\0/d/xray-engine\0--data-dir\0/d/engine-data\0",
             "/proc/8/cmdline": b"/system/bin/linker64\0/d/other\0--data-dir\0/d/engine-data\0"}
    monkeypatch.setattr(android.os, "name", "posix")
    monkeypatch.setattr(android.os.path, "isdir", lambda path: True)
    monkeypatch.setattr(android, "open", lambda path, *_a, **_k: io.BytesIO(lines[path]), raising=False)
    assert android._is_engine(7, "/d/engine-data") and not android._is_engine(7, "/elsewhere")
    assert not android._is_engine(8, "/d/engine-data")


def test_a_stale_engine_ends_where_an_app_may_not_list_the_processes(android, monkeypatch, tmp_path):
    pid_file, killed = tmp_path / "engine.pid", []
    pid_file.write_text("77")

    def refused(_path):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(android.os, "name", "posix")
    monkeypatch.setattr(android.os.path, "isdir", lambda _path: True)
    monkeypatch.setattr(android.os, "listdir", refused)
    monkeypatch.setattr(android, "_is_engine", lambda pid, data_dir=None: pid == 77)
    monkeypatch.setattr(android, "_kill", killed.append)
    android.kill_stale_engines(str(pid_file), "/d/engine-data")
    assert killed == [77]


def test_free_space_of_a_folder_not_made_yet_is_its_own_disks(kodi, monkeypatch, tmp_path):
    space = importlib.import_module("resources.lib.space")
    asked = []
    monkeypatch.setattr(space.shutil, "disk_usage", lambda path: asked.append(str(path)) or types.SimpleNamespace(free=5))
    assert space.free(str(tmp_path / "no_backup" / "kodi-xray" / "engine")) == 5
    assert asked == [str(tmp_path)]  # not the profile's: on Android that can be another disk


def test_no_engine_for_this_device_is_external_with_one_toast_per_session(service, kodi, controller,
                                                                           monkeypatch):
    monkeypatch.setattr(controller, "internal_usable", lambda *_: False)
    kodi.settings["backend_url"] = "http://server:8000/"
    c = service
    assert c.engine_mode() == "external"
    assert c.settings()["backend_url"] == "http://server:8000"
    assert c.start_engine() is False and c.engine.starts == 0
    assert len(c.told) == 1 and "No Internal engine for this device" in c.told[0]
    again = controller.Controller()  # the service restarted in the same Kodi session
    again.start_engine()
    kodi.settings["engine_port"] = "8790"
    c.start_engine()
    assert len(c.told) == 1 and not again.told and kodi.toasts == []


# -- 5. actionable error toasts (external server) -------------------------------

@pytest.mark.parametrize("error, message", [
    (dict(message="x", refused=True), "Can\u2019t reach your X-Ray server. Check the server address."),
    (dict(message="x", kind="unreachable"), "Can\u2019t reach your X-Ray server. Check the server address."),
    (dict(message="x", status=401), "Finish Setup"),
    (dict(message="x", kind="timeout"), "The X-Ray server took too long. Try a longer timeout."),
    (dict(message="x", status=422), "The server can\u2019t read this picture source. Set Picture source to Screen capture."),
    (dict(message="x", kind="token"), "Finish Setup"),
    (dict(message="x", status=500), "Face analysis failed"),
])
def test_external_request_errors_say_what_to_do(service, kodi, error, message):
    c, api = service, service.api
    kodi.settings["engine_mode"] = "external"
    c.generation = 1
    feed(c, ("xray", 1, None, api.ApiError(**error)))
    assert c.toasts[-1] == message


def test_internal_engine_timeouts_keep_the_engine_message(service):
    c, api = service, service.api
    c.generation = 1
    feed(c, ("xray", 1, None, api.ApiError("x", kind="timeout")))
    assert c.toasts[-1] == "Face analysis failed"


def test_api_error_kinds_from_the_network(kodi):
    api = importlib.import_module("resources.lib.api")
    with pytest.raises(api.ApiError) as refused:
        api.XRayApi("http://127.0.0.1:9", "t", 1).get("/x")  # discard port: nothing listens
    assert refused.value.kind in ("refused", "unreachable", "timeout")
    with pytest.raises(api.ApiError) as bad:
        api.XRayApi("nonsense", "t", 1).get("/x")
    assert bad.value.kind == "unreachable"
    assert api.ApiError("x", status=404).kind == "http"


def test_missing_token_in_external_mode_is_a_token_error(service, kodi, controller):
    kodi.settings.update(engine_mode="external", backend_url="http://server:8000")
    c = service
    jobs = []
    c._thread = lambda target, name: jobs.append(target)
    c._spawn("xray", 1, "/api/v1/xray", {})
    jobs[0]()
    error = c.results.get_nowait()[3]
    assert error.kind == "token"


# -- 6. session start: skipped when it cannot work, warned once per outage --------

@pytest.fixture
def session(service, kodi, controller, monkeypatch):
    kodi.settings.update(engine_mode="external", backend_url="http://server:8000", linked_key="tok")
    monkeypatch.setattr(controller, "current_media", lambda **_: {"title": "Film"})
    spawned = []
    service._spawn = lambda kind, generation, path, payload: spawned.append(generation)
    service.spawned = spawned
    return service


def test_session_is_not_started_without_a_server_or_for_live_tv(session, kodi, controller, monkeypatch):
    c = session
    kodi.settings["linked_key"] = ""
    c.session_start()
    kodi.settings.update(linked_key="tok", backend_url="")
    c.session_start()
    assert c.spawned == []
    kodi.settings["backend_url"] = "http://server:8000"
    labels = {"Player.FilenameAndPath": "pvr://channels/tv/All/1.pvr"}
    monkeypatch.setattr(controller.xbmc, "getInfoLabel", lambda name: labels.get(name, ""))
    c.session_start()
    labels.clear()
    labels["VideoPlayer.ChannelName"] = "BBC One"
    c.session_start()
    assert c.spawned == []
    labels.clear()
    c.session_start()
    assert c.spawned == [c.playback_generation]


def test_session_unavailable_toast_once_per_outage(session, kodi):
    c, api = session, session.api
    error = api.ApiError("x", refused=True)
    feed(c, ("session", c.playback_generation, None, error))
    feed(c, ("session", c.playback_generation, None, error))
    assert c.toasts == ["Can\u2019t reach your X-Ray server. Check the server address."]
    feed(c, ("session", c.playback_generation, {}, None))  # back again
    feed(c, ("session", c.playback_generation, None, error))
    assert len(c.toasts) == 2


def test_session_result_of_an_earlier_playback_is_ignored(session, kodi):
    c, api = session, session.api
    old = c.playback_generation
    c.stop()
    feed(c, ("session", old, None, api.ApiError("x", refused=True)))
    assert c.toasts == []
    c.pause(manual=True)  # pausing does not start a new playback
    feed(c, ("session", c.playback_generation, {}, None))
    assert c.home.getProperty("XRay.Ready") == "true"


@pytest.mark.parametrize("startup", ["failed", "skipped", "pending", "ready"])
def test_xray_press_recovers_session_once(session, kodi, controller, monkeypatch, startup):
    c = session
    calls = []

    def spawn(kind, generation, path, payload):
        calls.append((kind, generation, path, payload))

    c._spawn = spawn
    generation = c.playback_generation
    failed = ("session", generation, None, c.api.ApiError("x", refused=True))
    if startup == "skipped":
        monkeypatch.setattr(controller, "current_media", lambda **_: None)
    c.session_start()
    if startup == "failed":
        feed(c, failed)
    elif startup == "ready":
        feed(c, ("session", generation, {"media_key": "film", "crew": []}, None))

    _press(c, kodi, controller, monkeypatch, spawn=spawn)
    if startup == "pending":
        assert [kind for kind, *_ in calls] == ["session", "xray"]
        feed(c, failed)  # the press raced the initial failure
    session_calls = [call for call in calls if call[0] == "session"]
    expected = 2 if startup in ("failed", "pending") else 1
    assert len(session_calls) == expected
    assert session_calls[-1][1:3] == (generation, "/api/v1/session/start")
    assert session_calls[-1][3]["media"] == {"title": "Film"}
    assert any(call[0] == "xray" for call in calls)

    if startup == "failed":
        assert c._session_pending
        feed(c, ("session", generation, {"media_key": "film", "crew": []}, None))
        assert c._media_now()["gallery"] and c._media_now()["media_key"] == "film"
    elif startup != "ready":
        assert c._session_pending
        feed(c, failed)
    c.close_overlay()
    _press(c, kodi, controller, monkeypatch, spawn=spawn)
    assert sum(call[0] == "session" for call in calls) == expected

    c.stop()
    c.session_start()
    feed(c, ("session", generation, {"media_key": "old"}, None))
    assert sum(call[0] == "session" for call in calls) == expected + 1 and c._session_pending


# -- 7. All cast is capped well below the request timeout --------------------------

def test_all_cast_uses_a_short_timeout(service, kodi, controller, monkeypatch):
    kodi.settings["timeout"] = "10"
    seen = {}

    class Api:
        def __init__(self, _url, _token, timeout):
            seen["timeout"] = timeout

        def get(self, _path):
            return {"cast": [1]}

    monkeypatch.setattr(controller, "XRayApi", Api)
    service.engine_live = True
    assert service._load_cast("movie:1") == {"cast": [1]}
    assert seen["timeout"] <= 3


# -- 9. the X-Ray press opens our own panel at once, with a bar; no toast ------------

def _press(c, kodi, controller, monkeypatch, capture=lambda: (b"\0" * 16, 2, 2), spawn=None):
    kodi.true |= {"VideoPlayer.IsFullscreen", "Player.Paused"}
    monkeypatch.setattr(controller, "active_video_player_id", lambda: 1)
    monkeypatch.setattr(controller, "capture_video", capture)
    monkeypatch.setattr(controller, "current_media", lambda **_: {"title": "Film"})
    monkeypatch.setattr(controller, "playback_position", lambda: 1.0)
    monkeypatch.setattr(controller, "video_color", lambda: "sdr")
    c._spawn = spawn or (lambda *_: None)
    c.manual_trigger()


def test_press_opens_the_analysing_panel_instead_of_a_toast(service, kodi, controller, panels, monkeypatch):
    c = service
    _press(c, kodi, controller, monkeypatch)
    assert c.toasts == [] and len(panels) == 1 and c.overlay is panels[0]
    assert panels[0].result["analysing"]["text"] == "Finding faces\u2026"


def test_the_bar_fills_in_the_time_answers_took_and_never_before_the_answer(service, kodi, controller, panels,
                                                                            monkeypatch):
    c = service
    clock = [100.0]
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    _press(c, kodi, controller, monkeypatch)
    clock[0] += 1.5  # half of the 3 s a screen picture is expected to take
    c._analysing_tick()
    clock[0] += 30.0  # far longer than expected
    c._analysing_tick()
    assert panels[0].progress[0] == pytest.approx(0.45) and 0.95 < panels[0].progress[1] < 1.0
    c._took()
    assert c._expected["/api/v1/xray/frame"] == pytest.approx((3.0 + 31.5) / 2)  # the next bar is slower


def test_back_while_analysing_drops_the_answer(service, kodi, controller, panels, monkeypatch):
    c = service
    _press(c, kodi, controller, monkeypatch)
    generation = c.generation
    panels[0].cancelled = True
    panels[0].close()
    assert c.overlay is None and c.generation == generation + 1


def test_a_problem_is_written_on_the_panel_and_it_closes_by_itself(service, kodi, controller, panels,
                                                                   monkeypatch):
    c = service
    clock = [100.0]
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])

    def no_picture():
        raise controller.CaptureError("video frame capture failed")

    monkeypatch.setattr(controller, "android_surface_video", lambda: False)
    _press(c, kodi, controller, monkeypatch, capture=no_picture)
    assert panels[0].result["analysing"]["error"] == "Couldn\u2019t capture the frame" and kodi.toasts == []
    clock[0] += 3.9  # a short problem: about 4 s
    c._analysing_tick()
    assert not panels[0].closed
    clock[0] += 0.2
    c._analysing_tick()
    assert panels[0].closed and c.overlay is None


def test_without_the_panel_a_problem_waits_for_the_next_press(service, kodi, controller, panels, monkeypatch):
    service._problem("Face analysis failed")
    assert service.toasts == ["Face analysis failed"] and kodi.toasts == [] and service._later == "Face analysis failed"
    _press(service, kodi, controller, monkeypatch)
    assert panels[0].notices == ["Face analysis failed"] and service._later is None


@pytest.mark.parametrize("surface, toast", [
    (True, ("Can\u2019t capture video with MediaCodec (Surface)",
            "In X-Ray settings, set Playback \u203a Picture source to Video file.")),
    (False, ("Couldn\u2019t capture the frame", None)),
])
def test_empty_capture_names_android_surface_when_it_is_on(service, kodi, controller, monkeypatch, surface, toast):
    """Issue #1: Kodi on Android plays through MediaCodec (Surface) by default, which hides the
    picture from RenderCapture; the toast says so and what to do instead of a generic error."""
    c = service
    kodi.true |= {"VideoPlayer.IsFullscreen"}
    monkeypatch.setattr(controller, "active_video_player_id", lambda: 1)

    def no_picture():
        raise controller.CaptureError("video frame capture failed")

    monkeypatch.setattr(controller, "capture_video", no_picture)
    monkeypatch.setattr(controller, "android_surface_video", lambda: surface)
    c._spawn = lambda *_: None
    c.manual_trigger()
    state = c.overlay.result["analysing"]
    assert (state["error"], state["advice"]) == toast and kodi.toasts == []
    assert c._analysing["close_at"] - c._analysing["started"] == pytest.approx(10.0 if surface else 4.0, abs=0.5)


def test_android_surface_video_needs_android_and_both_settings(kodi, monkeypatch):
    module = importlib.import_module("resources.lib.kodi")
    values = {}
    monkeypatch.setattr(module, "json_rpc", lambda _m, p: {"value": values.get(p["setting"])})
    kodi.true.discard("System.Platform.Android")
    values.update({"videoplayer.usemediacodec": True, "videoplayer.usemediacodecsurface": True})
    assert not module.android_surface_video()  # not Android
    kodi.true.add("System.Platform.Android")
    assert module.android_surface_video()
    values["videoplayer.usemediacodecsurface"] = False
    assert not module.android_surface_video()
    values.update({"videoplayer.usemediacodec": False, "videoplayer.usemediacodecsurface": True})
    assert not module.android_surface_video()  # Surface only counts with MediaCodec on


# -- 10. the panel is never activated once the service stops ----------------------

def test_show_closes_instead_of_activating_when_stopping(service, controller, monkeypatch):
    calls = []

    class Overlay:
        def show(self):
            calls.append("show")
            stop["now"] = True  # the stop arrives while the panel is being built

        def activate(self, *_):
            calls.append("activate")

        def close(self):
            calls.append("close")

    stop = {"now": False}
    monkeypatch.setattr(controller, "stopping", lambda: stop["now"])
    monkeypatch.setattr(controller, "create_overlay", lambda *_: Overlay())
    monkeypatch.setattr(controller, "load_adapter", lambda: _PanelAdapter())
    service._show({"people": [], "media_key": "m"})
    assert calls == ["show", "close"] and service.overlay is None


# -- 11. portraits: atomic write, numeric ids --------------------------------------

def test_portrait_is_written_atomically_and_accepts_numeric_ids(kodi, tmp_path):
    api = importlib.import_module("resources.lib.api")
    client = api.XRayApi("http://server", "t")
    paths = []

    def request(_method, path, **_):
        paths.append(path)
        return 200, "image/jpeg", b"jpeg"

    client._request = request
    target = str(tmp_path / "p.jpg")
    client.download_portrait(42, target)
    assert paths == ["/api/v1/people/42/portrait"]
    assert open(target, "rb").read() == b"jpeg" and not os.path.exists(target + ".tmp")


def test_add_portraits_hashes_numeric_ids(service, controller, tmp_path):
    class Api:
        def download_portrait(self, actor_id, target):
            open(target, "wb").write(b"x")

    result = {"people": [{"actor": {"id": 7}}]}
    controller.Controller._add_portraits(Api(), result)
    assert result["people"][0]["portrait"].endswith(".jpg")


def test_missing_portraits_download_together_and_all_arrive_before_the_panel(service, controller, tmp_path):
    import threading
    import time

    running, most = [0], [0]
    lock = threading.Lock()

    class Api:
        def download_portrait(self, actor_id, target):
            with lock:
                running[0] += 1
                most[0] = max(most[0], running[0])
            time.sleep(0.15)
            open(target, "wb").write(b"x")
            with lock:
                running[0] -= 1

    result = {"people": [{"actor": {"id": 100 + n}} for n in range(6)]}
    seen = []
    started = time.monotonic()
    controller.Controller._add_portraits(Api(), result, on_photo=lambda got, total: seen.append((got, total)))
    assert time.monotonic() - started < 0.15 * 6 / 2  # not one after another
    assert most[0] == controller.PORTRAIT_DOWNLOADS
    assert all(p["portrait"].endswith(".jpg") for p in result["people"])  # every photo before return
    assert seen[0] == (0, 6) and seen[-1] == (6, 6)


def test_one_download_for_a_photo_two_people_share(service, controller, tmp_path):
    asked = []

    class Api:
        def download_portrait(self, actor_id, target):
            asked.append(actor_id)
            open(target, "wb").write(b"x")

    result = {"people": [{"actor": {"id": 901}}, {"actor": {"id": 901}}, {"actor": {"id": 902}}]}
    controller.Controller._add_portraits(Api(), result)
    assert sorted(asked) == [901, 902]
    assert all(p["portrait"].endswith(".jpg") for p in result["people"])


# -- 12. timeout setting is at least 1 s -------------------------------------------

@pytest.mark.parametrize("value, expected", [("0", 1.0), ("-3", 1.0), ("", 10.0), ("abc", 10.0), ("12", 12.0)])
def test_timeout_setting_is_clamped(service, kodi, value, expected):
    kodi.settings["timeout"] = value
    assert service.settings()["timeout"] == expected


# -- 13. manual run without the service ---------------------------------------------

def test_manual_run_without_service_only_says_so(service, kodi, controller, monkeypatch):
    monkeypatch.setattr(controller, "Controller", lambda: pytest.fail("no second controller"))
    controller.run_manual()
    assert kodi.oks == ["X-Ray service isn\u2019t running. Restart Kodi or re-enable the add-on."] and not kodi.toasts
    controller.HOME.setProperty("XRay.Service", "true")
    controller.run_manual()
    assert controller.HOME.getProperty("XRay.Manual") == "true" and len(kodi.oks) == 1


# -- 14. setting name in the person-page toasts -------------------------------------

def test_missing_app_toast_names_the_setting(service):
    assert service._missing("plugin.video.fen", "Fen") is True
    assert service.toasts == ["Fen isn\u2019t installed: change Settings \u203a Playback \u203a Person page"]


# -- 8. engine download: cancel is quiet, never a modal on abort ---------------------

@pytest.fixture
def dialogs(service, kodi, controller, monkeypatch):
    shown = []

    class Progress:
        def create(self, *_):
            pass

        def update(self, *_):
            pass

        def close(self):
            pass

    controller.xbmcgui.DialogProgressBG = Progress
    controller.xbmcgui.Dialog.ok = lambda self, _heading, message: shown.append(message)
    return shown


@pytest.mark.parametrize("state, aborting", [("cancelled", False), ("error", True), ("current", True)])
def test_install_engine_is_quiet_when_cancelled_or_aborting(dialogs, kodi, controller, monkeypatch,
                                                            state, aborting):
    kodi.aborting = aborting
    monkeypatch.setattr(controller, "download_engine", lambda *_a, **_k: (state, "msg"))
    controller.install_engine()
    assert dialogs == [] and kodi.toasts == []


def test_install_engine_reports_a_real_error(dialogs, controller, monkeypatch):
    monkeypatch.setattr(controller, "download_engine", lambda *_a, **_k: ("error", "Engine download failed: x"))
    assert controller.install_engine() == "Engine download failed: x"
    assert dialogs == ["Engine download failed: x"]


def test_update_says_from_which_build_to_which(download, monkeypatch):
    """Owner, 2026-12-12: an update says from where to where; a first install just names it."""
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    monkeypatch.setattr(download["engine"], "installed_version", lambda: "engine-v8")
    assert download["engine"].download_engine()[1] == "Internal engine updated: engine-v8 \u2192 engine-v9."
    monkeypatch.setattr(download["engine"], "installed_version", lambda: None)
    assert download["engine"].download_engine(force=True)[1] == "Internal engine engine-v9 installed."


def test_install_engine_shows_the_result_in_its_dialog_then_closes(dialogs, kodi, controller, monkeypatch):
    seen = []
    real = controller.xbmcgui.DialogProgressBG
    class Shown(real):
        def update(self, percent, heading, text):
            seen.append((percent, text))
    controller.xbmcgui.DialogProgressBG = Shown
    monkeypatch.setattr(controller, "download_engine",
                        lambda *_a, **_k: ("installed", "Internal engine updated: engine-v14 \u2192 engine-v15."))
    assert controller.install_engine() is None
    assert seen[-1] == (100, "Internal engine updated: engine-v14 \u2192 engine-v15.")
    assert dialogs == [] and kodi.toasts == []  # in the progress dialog: no OK to press, no notice


# -- 2/3/8. download_engine: rollback, unsafe members, cancel without a size ---------

def make_tar(members):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for info, data in members:
            archive.addfile(info, io.BytesIO(data) if data is not None else None)
    return buffer.getvalue()


def file_member(name, data=b"bin"):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    return info, data


@pytest.fixture
def download(kodi, monkeypatch, tmp_path):
    engine = importlib.import_module("resources.lib.engine")
    import hashlib

    state = {"archive": b"", "length": True}

    class Response:
        def __init__(self, data):
            self.body = io.BytesIO(data)
            self.headers = {"Content-Length": str(len(data))} if state["length"] else {}

        def read(self, size=-1):
            return self.body.read(size)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def urlopen(url, timeout=None):
        if url == "sha":
            return Response(hashlib.sha256(state["archive"]).hexdigest().encode())
        return Response(state["archive"])

    monkeypatch.setattr(engine, "engine_asset", lambda: "xray-engine-linux-x86_64.tar.gz")
    monkeypatch.setattr(engine, "latest_release", lambda _asset: ("engine-v9", "url", "sha"))
    monkeypatch.setattr(engine.urllib.request, "urlopen", urlopen)
    live = tmp_path / "engine" / "xray-engine"
    live.mkdir(parents=True)
    (live / "xray-engine").write_text("old")
    state["engine"], state["live"] = engine, live
    return state


def test_update_installs_and_swaps(download):
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    assert download["engine"].download_engine(force=True)[0] == "installed"
    assert (download["live"] / "xray-engine").read_text() == "new"
    assert not (download["live"].parent / ".old").exists()


def test_archive_without_the_engine_folder_keeps_the_old_engine(download):
    download["archive"] = make_tar([file_member("other/xray-engine")])
    state, message = download["engine"].download_engine(force=True)
    assert state == "error" and "no xray-engine folder" in message
    assert (download["live"] / "xray-engine").read_text() == "old"


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE])
def test_archive_with_links_is_refused(download, kind):
    link = tarfile.TarInfo("xray-engine/lib.so")
    link.type, link.linkname = kind, "/etc/passwd"
    download["archive"] = make_tar([file_member("xray-engine/xray-engine"), (link, None)])
    state, message = download["engine"].download_engine(force=True)
    assert state == "error" and "unsafe archive" in message
    assert (download["live"] / "xray-engine").read_text() == "old"


@pytest.mark.parametrize("target", ["../../etc/passwd", "../../outside.so"])
def test_archive_with_a_link_out_of_the_engine_is_refused(download, target):
    link = tarfile.TarInfo("xray-engine/_internal/lib.so")
    link.type, link.linkname = tarfile.SYMTYPE, target
    download["archive"] = make_tar([file_member("xray-engine/xray-engine"), (link, None)])
    state, message = download["engine"].download_engine(force=True)
    assert state == "error" and "unsafe archive" in message
    assert (download["live"] / "xray-engine").read_text() == "old"


def test_archive_with_pyinstaller_library_links_installs_without_them(download):
    """Engines up to v26 alias _internal/lib.so to pkg.libs/lib.so. The library is installed,
    the alias never reaches the profile (profile backups, owner 2026-12-16)."""
    link = tarfile.TarInfo("xray-engine/_internal/libz.so")
    link.type, link.linkname = tarfile.SYMTYPE, "numpy.libs/libz.so"
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new"),
                                    file_member("xray-engine/_internal/numpy.libs/libz.so", b"lib"), (link, None)])
    state, message = download["engine"].download_engine(force=True)
    assert state == "installed", message
    assert (download["live"] / "xray-engine").read_bytes() == b"new"
    assert (download["live"] / "_internal" / "numpy.libs" / "libz.so").read_bytes() == b"lib"
    assert not os.path.lexists(str(download["live"] / "_internal" / "libz.so"))
    assert download["engine"]._not_plain(str(download["live"].parent)) == []


@pytest.mark.parametrize("name,target", [
    ("xray-engine/_internal/libz.so", "numpy/libz.so"),           # not a .libs folder
    ("xray-engine/_internal/libz.so", "numpy.libs/other.so"),     # another name
    ("xray-engine/_internal/libz.so", "numpy.libs/libz.so"),      # target missing from the archive
    ("xray-engine/_internal/av/libz.so", "numpy.libs/libz.so"),   # not at the top of _internal
    ("xray-engine/_internal/libz.so", "numpy.libs"),              # a folder alias
])
def test_archive_with_other_links_is_refused(download, name, target):
    link = tarfile.TarInfo(name)
    link.type, link.linkname = tarfile.SYMTYPE, target
    members = [file_member("xray-engine/xray-engine", b"new"), (link, None)]
    if target != "numpy.libs/libz.so" or name.endswith("av/libz.so"):
        members.append(file_member("xray-engine/_internal/numpy.libs/libz.so", b"lib"))
    download["archive"] = make_tar(members)
    state, message = download["engine"].download_engine(force=True)
    assert state == "error" and "unsafe archive" in message
    assert (download["live"] / "xray-engine").read_text() == "old"


needs_symlinks = pytest.mark.skipif(os.name == "nt", reason="symlinks need admin rights on Windows")


def v26_tree(live):
    """An installed engine-v26 on Linux: 8 aliases in _internal (profile backup incident)."""
    internal = live / "_internal"
    for folder, names in (("av.libs", ["libavcodec-1.so.63", "libavutil-2.so.61"]),
                          ("numpy.libs", ["libscipy_openblas64_-3.so"])):
        (internal / folder).mkdir(parents=True, exist_ok=True)
        for name in names:
            (internal / folder / name).write_bytes(b"lib")
            os.symlink(folder + "/" + name, str(internal / name))


@needs_symlinks
def test_installed_v26_loses_its_library_links_and_keeps_the_libraries(download):
    engine, live = download["engine"], download["live"]
    v26_tree(live)
    assert len(engine._not_plain(str(live.parent))) == 3
    assert engine.repair_engine() == []
    internal = live / "_internal"
    assert sorted(os.listdir(str(internal))) == ["av.libs", "numpy.libs"]
    assert (internal / "av.libs" / "libavcodec-1.so.63").read_bytes() == b"lib"
    assert (live / "xray-engine").read_text() == "old"
    assert engine._not_plain(str(live.parent)) == []  # the kept lock file is an empty plain file


@needs_symlinks
def test_repair_never_touches_a_link_it_does_not_know(download, tmp_path):
    engine, live = download["engine"], download["live"]
    outside = tmp_path / "user-file"
    outside.write_text("mine")
    (live / "_internal").mkdir()
    os.symlink(str(outside), str(live / "_internal" / "libz.so"))   # not a pkg.libs alias
    os.symlink("missing.libs/libq.so", str(live / "_internal" / "libq.so"))  # target gone
    left = engine.repair_engine()
    assert sorted(os.path.basename(path) for path in left) == ["libq.so", "libz.so"]
    assert outside.read_text() == "mine"


def test_hard_linked_engine_file_becomes_a_file_of_its_own(download, tmp_path):
    engine, live = download["engine"], download["live"]
    other = tmp_path / "elsewhere"
    os.link(str(live / "xray-engine"), str(other))
    assert engine.repair_engine() == []
    assert os.stat(str(live / "xray-engine")).st_nlink == 1
    assert (live / "xray-engine").read_text() == "old" and other.read_text() == "old"


def test_repair_clears_install_leftovers_but_waits_for_a_running_install(download):
    engine, live = download["engine"], download["live"]
    target = live.parent
    (target / ".staging" / "xray-engine").mkdir(parents=True)
    (target / ".old").mkdir()
    (target / "tmpabc.tar.gz").write_bytes(b"partial")
    held = engine._take_install_lock(str(target))  # another interpreter is installing
    assert engine.repair_engine() is None
    assert (target / ".staging").exists() and (target / "tmpabc.tar.gz").exists()
    engine._release_install_lock(held)
    assert engine.repair_engine() == []
    assert sorted(os.listdir(str(target))) == [".install.lock", "xray-engine"]  # an empty plain file


def test_half_done_update_is_recovered_while_a_download_is_flagged(download, monkeypatch):
    """Review 1.4.2 #4: every real download sets XRay.Downloading first, and recover_engine
    returned at once: a failed download left only .old. Under the install lock it recovers."""
    class Busy:
        def __init__(self, *_):
            pass

        def getProperty(self, key):
            return "true" if key == "XRay.Downloading" else ""

    monkeypatch.setattr(sys.modules["xbmcgui"], "Window", Busy)
    live = download["live"]
    os.rename(live, live.parent / ".old")
    download["archive"] = make_tar([file_member("other/x")])
    assert download["engine"].download_engine(force=True)[0] == "error"
    assert (live / "xray-engine").read_text() == "old"
    assert not (live.parent / ".old").exists()


def test_a_failed_swap_never_loses_the_only_engine(download, monkeypatch):
    engine, live = download["engine"], download["live"]
    os.rename(live, live.parent / ".old")
    real = os.rename

    def rename(src, dst):
        if src.endswith(os.path.join(".staging", "xray-engine")):
            raise OSError("busy")
        return real(src, dst)

    monkeypatch.setattr(engine, "_recover_locked", lambda _target: None)  # as if recovery missed it
    monkeypatch.setattr(engine.os, "rename", rename)
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    assert engine.download_engine(force=True)[0] == "error"
    assert (live / "xray-engine").read_text() == "old"


def test_hard_link_that_cannot_be_replaced_is_reported_and_reinstalled(download, monkeypatch, tmp_path):
    """Review 1.4.2 #2: Windows refuses to replace a file a running engine holds. No .plain-*
    copy is left, the rest of the repair goes on and the same version is installed again."""
    engine, live = download["engine"], download["live"]
    (live.parent / "version.txt").write_text("engine-v9")
    os.link(str(live / "xray-engine"), str(tmp_path / "elsewhere"))
    real = os.replace

    def replace(src, dst):
        if dst == str(live / "xray-engine"):
            raise PermissionError("in use")
        return real(src, dst)

    monkeypatch.setattr(engine.os, "replace", replace)
    left = engine.repair_engine()
    assert left == [str(live / "xray-engine")]
    assert not [name for name in os.listdir(str(live)) if name.startswith(".plain-")]
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    assert engine.download_engine()[0] == "installed"  # still held: a clean reinstall, no error
    assert (live / "xray-engine").read_bytes() == b"new"
    assert (tmp_path / "elsewhere").read_text() == "old"


class FakeStat:
    def __init__(self, mode, nlink=1, attributes=0, tag=0):
        self.st_mode, self.st_nlink = mode, nlink
        self.st_file_attributes, self.st_reparse_tag = attributes, tag


@pytest.mark.parametrize("info,linked", [
    (FakeStat(0o100644, attributes=0x400, tag=0x80000017), False),  # WOF compressed file
    (FakeStat(0o100644, attributes=0x400, tag=0x9000601A), False),  # cloud file (OneDrive)
    (FakeStat(0o100644, nlink=0), False),                            # Windows could not tell
    (FakeStat(0o040755, attributes=0x400, tag=0xA0000003), True),   # junction
    (FakeStat(0o100644, attributes=0x400, tag=0xA000000C), True),   # file symlink
    (FakeStat(0o120777), True),                                      # posix symlink
])
def test_only_real_links_count_as_links(download, monkeypatch, tmp_path, info, linked):
    """Review 1.4.2 #5: compressed or cloud files and an unknown link count never failed an install."""
    engine = download["engine"]
    path = tmp_path / "probe"
    path.write_text("x")
    real = os.lstat
    monkeypatch.setattr(engine.os, "lstat", lambda p: info if str(p) == str(path) else real(p))
    assert engine._not_plain(str(path)) == ([str(path)] if linked else [])


def test_newer_engine_is_kept_only_while_it_is_there(download):
    """Review 1.4.2 #6: "Keeping the newer installed Internal engine" with no engine at all."""
    engine, live = download["engine"], download["live"]
    (live.parent / "version.txt").write_text("engine-v20")
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"older")])
    os.unlink(str(live / "xray-engine"))
    assert engine.download_engine()[0] == "installed"
    assert (live / "xray-engine").read_bytes() == b"older"


def test_a_linked_version_file_is_replaced_never_written_through(download, tmp_path):
    engine, live = download["engine"], download["live"]
    outside = tmp_path / "outside.txt"
    outside.write_text("mine")
    os.link(str(outside), str(live.parent / "version.txt"))
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    assert engine.download_engine(force=True)[0] == "installed"
    assert outside.read_text() == "mine"
    assert (live.parent / "version.txt").read_text() == "engine-v9"
    assert os.stat(str(live.parent / "version.txt")).st_nlink == 1


def test_a_clean_engine_is_walked_once_until_it_changes(download, monkeypatch):
    """Review 1.4.2 #8: service start and every engine start walked the whole engine again."""
    engine, live = download["engine"], download["live"]
    walks = []
    real = engine._not_plain
    monkeypatch.setattr(engine, "_not_plain", lambda root: walks.append(root) or real(root))
    engine._CLEAN[0] = None
    assert engine.repair_engine() == []
    assert engine.repair_engine() == []
    assert len(walks) == 1
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    assert engine.download_engine(force=True)[0] == "installed"
    walks.clear()
    assert engine.repair_engine() == []
    assert len(walks) == 1


def test_a_relative_profile_path_is_never_repaired(download, monkeypatch):
    engine = download["engine"]
    monkeypatch.setattr(engine, "engine_dir", lambda: "engine")
    assert engine.repair_engine() is None


@needs_symlinks
def test_a_linked_engine_folder_is_left_alone(download, tmp_path):
    """Review 1.4.2 #1: nothing behind a linked engine folder is cleaned or deleted."""
    engine, live = download["engine"], download["live"]
    target = live.parent
    outside = tmp_path / "outside"
    os.rename(str(target), str(outside))
    (outside / ".staging").mkdir()
    (outside / "tmp1.tar.gz").write_bytes(b"x")
    os.symlink(str(outside), str(target))
    assert engine.repair_engine() == [str(target)]
    assert (outside / ".staging").exists() and (outside / "tmp1.tar.gz").exists()
    assert not (outside / ".install.lock").exists()
    assert engine.download_engine(force=True)[0] == "error"


@needs_symlinks
def test_leftovers_are_removed_without_following_links(download, tmp_path):
    engine, live = download["engine"], download["live"]
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("mine")
    (live.parent / ".old").mkdir()
    os.symlink(str(outside), str(live.parent / ".old" / "inner"))
    os.symlink(str(outside), str(live.parent / ".staging"))
    assert engine.repair_engine() == []
    assert (outside / "keep").read_text() == "mine"
    assert not os.path.lexists(str(live.parent / ".staging"))


@needs_symlinks
def test_same_version_engine_is_current_only_once_it_is_plain(download):
    engine, live = download["engine"], download["live"]
    (live.parent / "version.txt").write_text("engine-v9")
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    v26_tree(live)
    assert engine.download_engine()[0] == "current"  # the aliases went, nothing downloaded
    assert (live / "xray-engine").read_text() == "old"
    assert engine._not_plain(str(live.parent)) == []
    os.symlink("/etc/passwd", str(live / "_internal" / "libx.so"))
    assert engine.download_engine()[0] == "installed"  # an unknown link: a clean reinstall
    assert (live / "xray-engine").read_text() == "new"
    assert engine._not_plain(str(live.parent)) == []


def test_failed_rename_rolls_the_old_engine_back(download, monkeypatch):
    engine = download["engine"]
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    real = os.rename

    def rename(src, dst):
        if src.endswith(os.path.join(".staging", "xray-engine")):
            raise OSError("busy")
        return real(src, dst)

    monkeypatch.setattr(engine.os, "rename", rename)
    assert engine.download_engine(force=True)[0] == "error"
    assert (download["live"] / "xray-engine").read_text() == "old"
    assert not (download["live"].parent / ".old").exists()


def test_half_done_update_is_recovered(download):
    live = download["live"]
    os.rename(live, live.parent / ".old")  # an older add-on stopped between the two renames
    download["archive"] = make_tar([file_member("other/x")])
    download["engine"].download_engine(force=True)
    assert (live / "xray-engine").read_text() == "old"


def test_cancel_without_content_length_is_quiet(download):
    download["length"] = False
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    asked = []
    state, _ = download["engine"].download_engine(lambda percent: asked.append(percent) or True, force=True)
    assert state == "cancelled" and asked
    assert (download["live"] / "xray-engine").read_text() == "old"


def test_prereleases_are_skipped(kodi, monkeypatch):
    engine = importlib.import_module("resources.lib.engine")
    asset = "xray-engine-linux-x86_64.tar.gz"
    assets = [{"name": asset, "browser_download_url": "a"}, {"name": asset + ".sha256", "browser_download_url": "s"}]
    releases = [{"tag_name": "engine-v10", "prerelease": True, "assets": assets},
                {"tag_name": "engine-v9", "assets": assets}]

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(engine.urllib.request, "urlopen", lambda *_a, **_k: Response(json.dumps(releases).encode()))
    assert engine.latest_release(asset)[0] == "engine-v9"


# -- person pages: library cast has kodi: ids, every app must still open ---------

def test_tmdb_helper_opens_library_cast_by_name(service, kodi, monkeypatch):
    c = service
    opened = []
    monkeypatch.setattr(c, "_open_videos", lambda url, prefix: opened.append(url))
    kodi.true.add("System.HasAddon(plugin.video.themoviedb.helper)")
    c._open_in_tmdbhelper("kodi:0123abcd", "Chiwetel Ejiofor")
    c._open_in_tmdbhelper("tmdb:5294", "Chiwetel Ejiofor")
    assert opened[0].endswith("tmdb_type=person&query=Chiwetel+Ejiofor")
    assert opened[1].endswith("tmdb_type=person&tmdb_id=5294")
    assert not kodi.toasts


def test_browsing_an_add_on_root_is_remembered(service, kodi, monkeypatch):
    """Kodi has Window.IsMedia (not IsMediaWindow); at an add-on's root the focused
    item is ".." with the path "plugin://", so only the folder path names the add-on."""
    c = service
    xbmc = sys.modules["xbmc"]
    labels = {"Container.FolderPath": "plugin://plugin.video.pov/", "ListItem.FolderPath": "plugin://"}
    monkeypatch.setattr(xbmc, "getInfoLabel", lambda name: labels.get(name, ""))
    kodi.true.discard("Window.IsActive(fullscreenvideo)")
    kodi.true.add("Window.IsMedia")
    c.last_plugin, c._browse_at = "plugin.video.themoviedb.helper", 0.0
    c._track_browsing()
    assert c.last_plugin == "plugin.video.pov"


# -- cast photos still coming: "1/2 Getting cast photos", then "2/2 Matching faces" -------------

def _press_recording(c, kodi, controller, monkeypatch, clock):
    spawned = []
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    _press(c, kodi, controller, monkeypatch)
    c._spawn = lambda kind, generation, path, payload: spawned.append((kind, generation, path))
    return spawned


def _session(c, **answer):
    c.playback_generation = 1
    feed(c, ("session", 1, dict({"media_key": "k1", "gallery_ready": 3, "gallery_queued": 9}, **answer), None))


CREW = [{"id": "tmdb:1", "name": "Ridley Scott", "job": "Director"}]


def test_a_session_answer_after_the_press_puts_the_crew_in_the_open_dock(service, kodi, controller, panels,
                                                                         monkeypatch):
    c = service
    c.playback_generation = 1
    _press(c, kodi, controller, monkeypatch)  # pressed before the session start answered
    assert panels[0].result["crew"] == []
    feed(c, ("session", 1, {"media_key": "k1", "crew": CREW, "gallery_ready": 3, "gallery_queued": 0}, None))
    assert panels[0].result["crew"] == CREW and panels[0].view == "analysing"


def test_the_dock_shows_the_crew_from_the_session_at_once(service, kodi, controller, panels, monkeypatch):
    c = service
    _session(c, crew=CREW, cast_scope="episode", gallery_queued=0)
    _press(c, kodi, controller, monkeypatch)
    assert panels[0].result["crew"] == CREW and panels[0].result["cast_scope"] == "episode"
    kodi.settings["show_crew"] = "false"
    panels[0].close()
    _press(c, kodi, controller, monkeypatch)
    assert panels[1].result["crew"] == []


def test_missing_photos_are_step_one_then_the_same_bar_matches(service, kodi, controller, panels, monkeypatch):
    c, clock = service, [100.0]
    _session(c, crew=CREW)  # an engine-v15 session: nine photos still to fetch
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    spawned = []
    monkeypatch.setattr(c, "_spawn", lambda kind, generation, path, payload: spawned.append((kind, path)), raising=False)
    kodi.true |= {"VideoPlayer.IsFullscreen", "Player.Paused"}
    monkeypatch.setattr(controller, "active_video_player_id", lambda: 1)
    monkeypatch.setattr(controller, "capture_video", lambda: (b"\0" * 16, 2, 2))
    monkeypatch.setattr(controller, "current_media", lambda **_: {"title": "Film"})
    monkeypatch.setattr(controller, "playback_position", lambda: 1.0)
    monkeypatch.setattr(controller, "video_color", lambda: "sdr")
    c.manual_trigger()
    panel, g = panels[0], c.generation
    assert spawned == [("gallery", "/api/v1/media/k1/gallery")]  # a quick look before the faces
    feed(c, ("gallery", g, {"gallery_ready": 0, "gallery_queued": 9}, None))
    assert panel.result["analysing"]["text"] == "1/2 Getting cast photos \u00b7 0 of 9"
    c._analysing_tick()
    assert panel.progress[-1] == 0
    clock[0] += 0.6
    c._analysing_tick()
    assert spawned[-1] == ("gallery", "/api/v1/media/k1/gallery") and len(spawned) == 2
    feed(c, ("gallery", g, {"gallery_ready": 9, "gallery_queued": 0}, None))
    assert spawned[-1] == ("xray", "/api/v1/xray/frame")
    assert panel.result["analysing"]["text"] == "2/2 Reading picture\u2026" and panel.progress[-1] == 0.0  # from the start
    c._progress = {"generation": g, "engine": (0.45, 0.6, clock[0]), "portraits": None, "step": ("matching", 1, 3)}
    c._analysing_tick()
    assert panel.result["analysing"]["text"] == "2/2 Matching faces \u00b7 2 of 3"
    feed(c, ("xray", g, {"people": [{"name": "A"}], "crew": CREW, "gallery_ready": 9, "gallery_queued": 0}, None))
    assert panel.view == "strip" and panel.result["people"] == [{"name": "A"}] and len(panels) == 1  # same dock


def test_photos_in_by_the_press_mean_one_step_without_a_counter(service, kodi, controller, panels, monkeypatch):
    c, clock = service, [100.0]
    _session(c, crew=CREW)
    spawned = _press_recording(c, kodi, controller, monkeypatch, clock)
    c._dispatch()
    feed(c, ("gallery", c.generation, {"gallery_ready": 9, "gallery_queued": 0}, None))
    assert spawned[-1][0] == "xray" and c._analysing["steps"] == 1
    assert not panels[0].result["analysing"]["text"].startswith(("1/2", "2/2"))


def test_empty_answer_short_of_photos_waits_and_offers_show_now(service, kodi, controller, panels, monkeypatch):
    c, clock = service, [100.0]
    _session(c, crew=CREW, gallery_queued=0)
    spawned = _press_recording(c, kodi, controller, monkeypatch, clock)
    g = c.generation
    feed(c, ("xray", g, {"people": [], "unknown_faces": 1, "gallery_ready": 5, "gallery_queued": 4}, None))
    panel = panels[0]
    assert panel.view == "analysing" and panel.show_now
    assert panel.result["analysing"]["text"] == "1/2 Getting cast photos \u00b7 5 of 9"
    panel.on_show_now()
    assert panel.view == "strip" and panel.result["people"] == []


def test_an_engine_before_15_asks_again_every_few_seconds(service, kodi, controller, panels, monkeypatch):
    c, clock = service, [100.0]
    _session(c)  # no crew in the answer: an older engine, no /gallery
    spawned = _press_recording(c, kodi, controller, monkeypatch, clock)
    c._dispatch()
    assert spawned == [("xray", c.generation, "/api/v1/xray/frame")]
    g = c.generation
    feed(c, ("xray", g, {"people": [], "gallery_ready": 3, "gallery_queued": 9}, None))
    assert panels[0].result["analysing"]["text"] == "Getting cast photos \u00b7 3 of 12"
    clock[0] += 3.1
    c._analysing_tick()
    assert spawned[-1] == ("xray", g, "/api/v1/xray/frame") and len(spawned) == 2
    feed(c, ("xray", g, {"people": [{"name": "A"}], "gallery_ready": 12, "gallery_queued": 0}, None))
    assert panels[0].view == "strip" and panels[0].result["people"] == [{"name": "A"}]


def test_back_while_photos_come_drops_every_late_answer(service, kodi, controller, panels, monkeypatch):
    c, clock = service, [100.0]
    _session(c, crew=CREW)
    spawned = _press_recording(c, kodi, controller, monkeypatch, clock)
    c._dispatch()
    g = c.generation
    panels[0].cancelled = True
    panels[0].close()
    feed(c, ("gallery", g, {"gallery_ready": 9, "gallery_queued": 0}, None))
    assert [s for s in spawned if s[0] == "xray"] == [] and c.overlay is None


@pytest.mark.parametrize("playing", [False, True])
def test_cancel_video_file_before_dispatch_does_not_open_another_dock(
        service, kodi, controller, panels, monkeypatch, playing):
    kodi.settings["frame_source"] = "file"
    kodi.true.add("VideoPlayer.IsFullscreen")
    monkeypatch.setattr(controller, "active_video_player_id", lambda: 1)

    def cancel():
        panels[0].cancelled = True
        panels[0].close()

    if playing:
        kodi.true.discard("Player.Paused")

        def pause(_resume):
            kodi.true.add("Player.Paused")
            service.pause()  # notification for the pause initiated by X-Ray

        monkeypatch.setattr(controller, "play_pause", pause)
        monkeypatch.setattr(controller.MONITOR, "waitForAbort", lambda _seconds: cancel() or False)
    service.manual_trigger()
    if not playing:
        assert service.due_at is not None
        cancel()
    service.tick()
    assert service.due_at is None and service.requests == 0
    assert len(panels) == 1 and panels[0].closed and service.overlay is None


@pytest.mark.parametrize("native", ["videoosd", "contextmenu"])
def test_show_now_yields_to_native_controls_opened_after_the_last_tick(
        service, kodi, controller, panels, monkeypatch, native):
    adapters = importlib.import_module("resources.lib.adapters")
    monkeypatch.setattr(controller, "load_adapter", lambda: adapters.GenericAdapter({}))
    builtin = []
    monkeypatch.setattr(controller.xbmc, "executebuiltin", lambda command, *_: builtin.append(command))

    def visible(expression):
        return all((part[1:] not in kodi.true) if part.startswith("!") else (part in kodi.true)
                   for part in expression.split(" + "))

    monkeypatch.setattr(controller.xbmc, "getCondVisibility", visible)
    _session(service, crew=CREW, gallery_queued=0)
    _press(service, kodi, controller, monkeypatch)
    g = service.generation
    answer = {"people": [], "unknown_faces": 1, "gallery_ready": 5, "gallery_queued": 4}
    feed(service, ("xray", g, answer.copy(), None))
    dock = panels[0]
    assert dock.show_now

    native_active = "Window.IsActive({})".format(native)
    kodi.true.add(native_active)
    assert native_active in service._adapter.visibility_condition()
    builtin.clear()
    dock.on_show_now()
    assert dock.closed and service.overlay is None and visible(native_active)
    assert not any(command.startswith("Dialog.Close(") for command in builtin)
    kodi.true.remove(native_active)
    dock.on_show_now()
    feed(service, ("xray", g, answer.copy(), None))
    assert len(panels) == 1 and service.overlay is None


def test_result_does_not_restart_automatic_pause_strip_during_video_file(
        service, kodi, controller, panels, monkeypatch):
    kodi.settings["frame_source"] = "file"
    kodi.true.update({"VideoPlayer.IsFullscreen", "Window.IsActive(seekbar)"})
    monkeypatch.setattr(controller, "active_video_player_id", lambda: 1)
    builtin = []
    monkeypatch.setattr(controller.xbmc, "executebuiltin", lambda command, *_: builtin.append(command))
    service.manual_trigger()
    service.due_at = None  # the Video file request is represented by the reply below
    service._analysing["phase"] = "match"
    feed(service, ("xray", service.generation, {"people": []}, None))
    service.tick()
    assert len(panels) == 1 and panels[0].view == "strip"
    assert not any(command.startswith("Dialog.Close(") for command in builtin)


def test_show_now_from_a_closed_dock_cannot_finish_the_next_press(service, kodi, controller, panels, monkeypatch):
    answer = {"people": [], "unknown_faces": 1, "gallery_ready": 5, "gallery_queued": 4}
    _session(service, crew=CREW, gallery_queued=0)
    _press(service, kodi, controller, monkeypatch)
    feed(service, ("xray", service.generation, answer.copy(), None))
    previous = panels[0]
    assert previous.show_now
    previous.close()

    _session(service, crew=CREW, gallery_queued=0)
    _press(service, kodi, controller, monkeypatch)
    feed(service, ("xray", service.generation, answer.copy(), None))
    current = panels[1]
    assert current.show_now
    previous.on_show_now()
    assert current.view == "analysing"

    controller.STOP.set()
    current.on_show_now()
    feed(service, ("xray", service.generation, answer.copy(), None))
    assert current.view == "analysing" and len(panels) == 2


@pytest.fixture
def progressive(service, kodi, controller, monkeypatch):
    c = service
    c.clock, c.calls, c.timings, c.captures = [100.0], [], [], []
    monkeypatch.setattr(controller.time, "monotonic", lambda: c.clock[0])
    monkeypatch.setattr(controller.diagnostics, "record_analysis", lambda *a: c.timings.append(a[1:]))

    def start(**session):
        c.playback_generation = 1
        if session:
            _session(c, crew=CREW, **session)
        else:
            c._session_pending = True
        _press(c, kodi, controller, monkeypatch,
               capture=lambda: c.captures.append(c.overlay) or (b"\0" * 16, 2, 2),
               spawn=lambda kind, g, path, payload: c.calls.append((kind, path, payload)))
        return c.generation

    c.press = start
    return c


def _answer(count=1, unknown=0, queued=0, ready=3):
    return {"media_key": "k1", "people": [{"actor": {"id": str(i)}, "accepted": True} for i in range(count)],
            "unknown_faces": unknown, "gallery_queued": queued, "gallery_ready": ready, "latency_ms": 123}


@pytest.mark.parametrize("flow", ["single", "credits", "legacy", "cancel", "disabled"])
def test_debug_timing_follows_press_through_workers_and_panel(progressive, kodi, controller, monkeypatch, flow):
    c = progressive
    c.engine_live = True
    c.playback_generation = 1
    c._session_pending = flow in ("credits", "cancel")
    c._session_ready = not c._session_pending
    kodi.settings.update(debug_logging="false" if flow == "disabled" else "true", show_portrait="true")
    first = _answer(unknown=flow in ("credits", "legacy", "cancel"), queued=1 if flow == "legacy" else 0)
    first["people"][0]["actor"]["name"] = "Private actor name"
    answers = iter((first, _answer(2, ready=8)))
    workers, logs = {}, []

    class Api:
        def post(self, path, payload):
            c.clock[0] += 0.25
            return next(answers)

        def get(self, path):
            c.clock[0] += 0.5
            return {"gallery_ready": 8, "gallery_queued": 0}

    def capture():
        c.clock[0] += 0.125
        return b"\0" * 16, 2, 2

    def prepare(_image, _pack=None):
        c.clock[0] += 0.125
        return object()

    def portraits(*_):
        c.clock[0] += 0.125

    def run_match():
        workers.pop("kodi-xray-xray")()
        c.clock[0] += 0.125  # reply is queued
        c.tick()

    monkeypatch.setattr(controller, "XRayApi", lambda *_: Api())
    monkeypatch.setattr(controller, "FrameImage", prepare)
    monkeypatch.setattr(controller.xbmc, "log", lambda message, *_: logs.append(message))
    monkeypatch.setattr(c, "_add_portraits", portraits)
    monkeypatch.setattr(c, "_thread", lambda target, name: workers.update({name: target}))
    monkeypatch.setattr(c, "_ping_engine", lambda: None)
    _press(c, kodi, controller, monkeypatch, capture=capture, spawn=c._spawn)
    panel = c.overlay
    show_result = panel.show_result
    refresh_result = panel.refresh_result

    def render(method, *args, **kwargs):
        if not kwargs.get("partial"):
            c.clock[0] += 0.25
        return method(*args, **kwargs)

    monkeypatch.setattr(panel, "show_result", lambda *a, **kw: render(show_result, *a, **kw))
    monkeypatch.setattr(panel, "refresh_result", lambda *a, **kw: render(refresh_result, *a, **kw))
    run_match()
    credits = gallery = retry = 0
    if flow in ("credits", "cancel"):
        c.clock[0] += 0.5
        c.tick()
        assert any("screen partial panel 1250 ms" in line for line in logs)
        assert not any("final stages" in line for line in logs)
        c.clock[0] += 1.5
        credits = 2000
        if flow == "cancel":
            panel.close()
        feed(c, ("session", 1, dict(_answer(ready=4, queued=2), crew=CREW), None))
        if flow == "cancel":
            assert "kodi-xray-gallery" not in workers
            assert not any("final stage" in line or "final panel" in line for line in logs)
            return
        workers.pop("kodi-xray-gallery")()
        gallery = 500
        c.tick()
        run_match()
    elif flow == "legacy":
        c.clock[0] += c.LEGACY_EVERY
        retry = c.LEGACY_EVERY * 1000
        c.tick()
        run_match()

    summaries = [line for line in logs if "final stages" in line]
    assert c._analysing is None and len(c.timings) == 1
    if flow == "disabled":
        assert c._analysis_timing is None and not summaries
        assert not any("analysis round trip" in line or "final panel" in line for line in logs)
        return
    passes = 2 if flow in ("credits", "legacy") else 1
    assert len(summaries) == 1
    prefix = "Kodi X-Ray: screen final stages (ms), "
    assert summaries[0].startswith(prefix)
    stages = dict(pair.split("=") for pair in summaries[0][len(prefix):].split(", "))
    assert {name: float(ms) for name, ms in stages.items()} == {
        "prepare": 125, "capture": 125, "gallery_wait": gallery, "credits_wait": credits, "retry_wait": retry,
        "roundtrip": 250 * passes, "portraits": 125 * passes, "match_other": 125 * passes, "panel": 250,
    }
    elapsed = sum(map(float, stages.values()))
    assert "Kodi X-Ray: screen final panel {:.0f} ms, people={}, analyses={}".format(elapsed, passes, passes) in logs


def test_progressive_complete_early_match_ends_even_when_more_photos_are_due(progressive, panels):
    c = progressive
    g = c.press(gallery_queued=18)
    feed(c, ("gallery", g, {"gallery_ready": 26, "gallery_queued": 18}, None))
    c.clock[0] += 3.012
    feed(c, ("xray", g, _answer(queued=18, ready=26), None))
    assert panels[0].view == "strip" and c._analysing is None
    assert c.timings[0][2] == pytest.approx(3012)
    c.clock[0] += 10
    feed(c, ("gallery", g, {"gallery_ready": 44}, None), ("xray", g, _answer(2), None),
         ("xray", g, None, RuntimeError("late")))
    assert len(c.last_people) == len(c.timings) == 1
    assert [x[0] for x in c.calls] == ["gallery", "xray"]


@pytest.mark.parametrize("delay", [0.0, 0.15, 0.2, 0.25])
@pytest.mark.parametrize("arrival", [0.12, 0.6])
def test_progressive_guest_grouping(progressive, panels, delay, arrival):
    c = progressive
    c.GROUP_SECONDS = delay
    g = c.press()
    c.clock[0] = 108.275
    feed(c, ("xray", g, _answer(3, unknown=1), None))
    c.clock[0] += 0.05
    feed(c, ("session", 1, dict(_answer(ready=4), crew=CREW), None))
    if delay and arrival > delay:
        c.clock[0] = 108.275 + delay
        c.tick()
        assert len(c.last_people) == 3
    c.clock[0] = 108.275 + arrival
    feed(c, ("xray", g, _answer(4, ready=4), None))
    assert len(c.last_people) == 4 and c._analysing is None and len(c.timings) == len(panels) == 1
    assert c.timings[0][2] == pytest.approx(8275 + 1000 * min(delay, arrival))
    assert len(c.calls) == 2 and c.calls[0][2] is c.calls[1][2] and c.captures == [None]


@pytest.mark.parametrize("finish", ["stable", "empty", "failed", "gallery_error", "other", "invalid", "flat"])
def test_progressive_follow_up_after_possible(progressive, panels, finish):
    c = progressive
    g = c.press(gallery_queued=0)
    first = _answer(queued=5)
    first["people"][0]["accepted"] = False
    feed(c, ("xray", g, first, None))
    assert panels[0].view == "strip" and c.last_people == first["people"]
    assert panels[0].partial and panels[0].fraction == 3 / 8
    c.clock[0] += 0.6
    c.tick()
    if finish == "gallery_error":
        feed(c, ("gallery", g, None, RuntimeError("offline")))
    else:
        feed(c, ("gallery", g, {"gallery_ready": 3 if finish == "flat" else 8, "gallery_queued": 0}, None))
        if finish != "flat":
            result = {"stable": dict(first, gallery_queued=0), "empty": _answer(0),
                      "other": dict(_answer(3), media_key="other"), "invalid": {}}.get(finish)
            feed(c, ("xray", g, result, RuntimeError("offline") if finish == "failed" else None))
    assert c._analysing is None and len(c.timings) == len(panels) == 1
    assert not panels[0].partial
    assert c.last_people == ([] if finish == "empty" else first["people"])
    assert len(c.calls) == (2 if finish in ("flat", "gallery_error") else 3)
    assert c.home.getProperty("XRay.State") == "ready" and c.captures == [None]


@pytest.mark.parametrize("end", ["back", "stop", "seek", "resume", "generation", "switch", "shutdown", "unpaused"])
def test_progressive_partial_never_reopens(progressive, kodi, controller, monkeypatch, panels, end):
    c = progressive
    g = c.press()
    feed(c, ("xray", g, _answer(3, unknown=1), None))
    c.clock[0] += 0.3
    feed(c, ("session", 1, dict(_answer(ready=4), crew=CREW), None))
    assert panels[0].view == "strip" and len(c.calls) == 2
    if end == "back":
        panels[0].close()  # cancelled is False after the strip has appeared
    elif end == "generation":
        c.generation += 1
    elif end == "shutdown":
        kodi.aborting = True
    elif end == "unpaused":
        kodi.true.remove("Player.Paused")
    elif end == "switch":
        monkeypatch.setattr(c, "_engine_for_playback", lambda: False)
        c.playback_started()
    else:
        getattr(c, end)()
    feed(c, ("xray", g, _answer(4), None), ("gallery", g, {"gallery_ready": 9}, None))
    assert len(panels) == len(c.timings) == 1 and len(panels[0].result["people"]) == 3


@pytest.mark.parametrize("source,delay", [("frame", 2), ("video", 5)])
def test_progressive_slow_photo_allows_one_intermediate_batch(progressive, source, delay):
    c = progressive
    if source == "frame":
        g = c.press(gallery_queued=0)
    else:
        _session(c, crew=CREW, gallery_queued=0)
        c.last_endpoint = "/api/v1/xray/video"
        c.last_payload = {"video_url": "test", "playback": {"position": 401.318}}
        c._spawn = lambda kind, g, path, payload: c.calls.append((kind, path, payload))
        c._open_analysing(c.last_endpoint)
        c._dispatch()
        g = c.generation

    def analyses():
        return [call for call in c.calls if call[0] == "xray"]

    def poll(elapsed, ready, queued):
        c.clock[0] = 100.0 + elapsed
        c.tick()
        assert c.calls[-1][0] == "gallery"
        feed(c, ("gallery", g, {"gallery_ready": ready, "gallery_queued": queued}, None))

    feed(c, ("xray", g, _answer(0, unknown=4, queued=8), None))
    poll(0.5, 4, 7)
    poll(delay - 0.5, 10, 1)
    assert len(analyses()) == 1 and not c.timings
    poll(delay, 10, 1)
    assert len(analyses()) == 2
    feed(c, ("xray", g, _answer(3, unknown=1, queued=1, ready=10), None))
    assert len(c.last_people) == 3 and c.timings[0][2] == pytest.approx(delay * 1000)
    poll(12, 11, 1)
    assert len(analyses()) == 2
    poll(30, 12, 0)
    feed(c, ("xray", g, _answer(4, ready=12), None))
    assert len(c.last_people) == 4 and c._analysing is None and len(c.timings) == 1
    assert len(analyses()) == 3 and all(call[2] is c.last_payload for call in analyses())
    assert c.captures == ([None] if source == "frame" else [])


def test_progressive_line_uses_only_current_reports_and_never_adds_requests(progressive):
    c = progressive
    g = c.press()
    feed(c, ("xray", g, _answer(3, unknown=1), None))
    c.clock[0] += 0.25
    c.tick()
    panel = c.overlay
    assert panel.partial and panel.fraction is None  # no credits yet
    feed(c, ("session", 1, dict(_answer(ready=4, queued=2), crew=CREW), None),
         ("gallery", g, {"gallery_ready": 4, "gallery_queued": 2}, None))
    assert panel.fraction == 4 / 6
    c.clock[0] += 0.6
    feed(c, ("gallery", g, {"gallery_ready": 6, "gallery_queued": 2}, None))
    assert panel.fraction == 6 / 8  # more jobs arrived, the loading dock count is capped at six
    c.clock[0] += 0.6
    feed(c, ("gallery", g, {"gallery_ready": 8, "gallery_queued": 0}, None))
    assert panel.partial and panel.fraction is None
    c._progress = {"generation": g, "engine": (0.45, 0.70, c.clock[0])}
    for _ in range(5):
        c.clock[0] += 0.5
        c.tick()
        assert panel.fraction == 0.45
    c._progress["portraits"] = (1, 4)
    c.tick()
    assert panel.fraction == 0.25
    feed(c, ("xray", g, _answer(4, ready=8), None))
    assert not panel.partial and len(c.timings) == 1
    assert [call[0] for call in c.calls] == ["xray", "gallery", "gallery", "gallery", "xray"]


@pytest.mark.parametrize("change", ["none", "done", "generation", "id", "legacy", "invalid"])
def test_progressive_sweep_poll_only_reaches_current_press(progressive, controller, monkeypatch, change):
    c = progressive
    g = c.press()
    c.engine_live = True
    pid = "current1"
    c._analysing["progress_id"] = pid
    c._progress = {"id": pid, "generation": g}
    box = {"x": .1, "y": .2, "w": .3, "h": .4}
    calls = []

    class Poll:
        def get(self, path):
            calls.append(path)
            if change == "id":
                c._progress = {"id": "different", "generation": g}
            if change == "generation":
                c.generation += 1
            data = dict(step="matching", fraction=.45, next=.9, faces_total=1, faces_done=0)
            if change != "legacy":
                data.update(pending_boxes=[box if change != "invalid" else dict(box, x=float("nan"))],
                            source="screen")
            return data

    class Done:
        def wait(self, _delay):
            return bool(calls)

        def is_set(self):
            return change == "done"

    monkeypatch.setattr(controller, "XRayApi", lambda *_: Poll())
    c._watch_progress(c.settings(), pid, g, Done())
    assert c.overlay.pending is None  # worker has no UI calls
    c.tick()
    assert calls == ["/api/v1/xray/progress/current1"]
    if change == "none":
        assert c.overlay.pending["boxes"] == [box]
        c._analysing["progress_id"] = "next"
        c.tick()
        assert c.overlay.pending is None
    else:
        assert c.overlay.pending is None
    c.overlay.close()
    assert c._progress is None


@pytest.mark.parametrize("slow,photos", [(True, True), (False, True), (False, False)])
def test_progressive_sweep_while_portraits_load_even_if_poll_missed_matching(
        progressive, controller, monkeypatch, kodi, slow, photos):
    c = progressive
    g = c.press(gallery_queued=0)
    c.engine_live = True
    kodi.settings["show_portrait"] = "true" if photos else "false"
    box = {"x": .1, "y": .2, "w": .3, "h": .4}
    response = dict(_answer(), source="screen", unknown_boxes=[])
    response["people"][0]["bbox"] = box
    calls, snapshots = [], []

    class Api:
        def post(self, path, payload):
            calls.append(path)
            return response

    def portraits(api, data, size, on_photo):
        on_photo(0, 1)
        c.clock[0] += 0.15 if slow else 0.01
        c.tick()
        snapshots.append(c.overlay.pending)
        data["people"][0]["portrait"] = "ready.jpg"

    monkeypatch.setattr(controller, "XRayApi", lambda *_: Api())
    monkeypatch.setattr(c, "_add_portraits", portraits)
    monkeypatch.setattr(c, "_thread", lambda target, name: target() if name.startswith("kodi-xray-xray") else None)
    monkeypatch.setattr(c, "_ping_engine", lambda: None)
    controller.Controller._spawn(c, "xray", g, c.last_endpoint, c.last_payload)
    assert calls == ["/api/v1/xray/frame"]
    if slow:
        assert snapshots[0]["boxes"] == [box]
    else:
        assert snapshots == ([None] if photos else [])
    c.tick()
    assert c._progress is None and c.overlay.view == "strip"
    assert ("portrait" in c.last_people[0]) == photos and len(c.timings) == 1


def test_progressive_grouped_guest_never_flashes_an_unknown_marker(progressive):
    c = progressive
    g = c.press()
    box = {"x": .1, "y": .2, "w": .3, "h": .4}
    feed(c, ("xray", g, dict(_answer(3, unknown=1), source="screen", unknown_boxes=[box]), None))
    assert c.overlay.pending is None
    c.clock[0] += 0.04
    feed(c, ("session", 1, dict(_answer(ready=4), crew=CREW), None))
    assert c.overlay.pending is None
    c.clock[0] += 0.08
    feed(c, ("xray", g, dict(_answer(4, ready=4), source="screen"), None))
    assert c.overlay.pending is None and len(c.last_people) == 4 and not c.overlay.partial


def test_progressive_empty_answer_scans_unknowns_until_cancel(progressive):
    c = progressive
    g = c.press(gallery_queued=0)
    box = {"x": .1, "y": .2, "w": .3, "h": .4}
    feed(c, ("xray", g, dict(_answer(0, unknown=1, queued=2), source="screen", unknown_boxes=[box]), None))
    assert c.overlay.pending["boxes"] == [box] and c.overlay.show_now
    c.overlay.close()
    feed(c, ("gallery", g, {"gallery_ready": 5}, None))
    assert c.overlay is None and c._progress is None


def test_progressive_growth_without_a_settled_session_switches_to_gallery(progressive):
    c = progressive
    g = c.press()
    feed(c, ("xray", g, _answer(3, unknown=1, queued=5), None))
    feed(c, ("session", 1, dict(_answer(ready=4, queued=4), crew=CREW), None))
    assert [x[0] for x in c.calls] == ["xray", "gallery"]
    feed(c, ("gallery", g, {"gallery_ready": 4, "gallery_queued": 4}, None))
    c.clock[0] += 2.1
    feed(c, ("gallery", g, {"gallery_ready": 7, "gallery_queued": 1}, None))
    feed(c, ("xray", g, _answer(4, ready=7, queued=1), None))
    assert len(c.last_people) == 4 and c._analysing is None
    assert [x[0] for x in c.calls] == ["xray", "gallery", "gallery", "xray"]


def test_progressive_no_growth_times_out_without_reanalysis(progressive):
    c = progressive
    g = c.press(gallery_queued=0)
    feed(c, ("xray", g, _answer(unknown=1, queued=5), None))
    for elapsed in (3, 60, 121):
        c.clock[0] = 100 + elapsed
        feed(c, ("gallery", g, {"gallery_ready": 3, "gallery_queued": 1}, None))
    assert len(c.last_people) == 1 and c._analysing is None
    assert [x[0] for x in c.calls] == ["xray", "gallery", "gallery", "gallery"]


def test_progressive_queued_final_wins_on_deadline_tick(progressive):
    c = progressive
    g = c.press()
    feed(c, ("xray", g, _answer(3, unknown=1), None))
    c.clock[0] += 0.05
    feed(c, ("session", 1, dict(_answer(ready=4), crew=CREW), None))
    c.clock[0] = 100.18
    c.results.put(("xray", g, dict(_answer(4, ready=4), latency_ms=456), None))
    c.clock[0] = 100.2
    c.tick()
    assert len(c.last_people) == 4 and len(c.timings) == 1 and c.timings[0][3] == 456


def test_progressive_same_deadline_when_second_partial_replaces_first(progressive):
    c = progressive
    g = c.press()
    feed(c, ("xray", g, _answer(1, unknown=2), None))
    c.clock[0] += 0.05
    feed(c, ("session", 1, dict(_answer(ready=4), crew=CREW), None))
    c.clock[0] += 0.1
    feed(c, ("xray", g, _answer(2, unknown=1, queued=1, ready=4), None))
    assert not c.timings
    c.clock[0] = 100.2
    c.tick()
    assert len(c.last_people) == 2 and c.timings[0][2] == pytest.approx(200)
    c.clock[0] += 1
    feed(c, ("gallery", g, {"gallery_ready": 5, "gallery_queued": 0}, None))
    feed(c, ("xray", g, _answer(3, ready=5, queued=1, unknown=1), None))
    assert c._analysing is None and len(c.last_people) == 3 and len(c.timings) == 1


def test_progressive_legacy_bounded_repeats_and_distinct_faces(progressive):
    c = progressive
    g = c.press()
    feed(c, ("session", 1, {"media_key": "k1"}, None))  # older engine, no /gallery
    result = _answer(queued=5)
    person = result["people"][0]
    result["people"].extend([dict(person), dict(person, bbox={"x": 0.3})])
    result.pop("unknown_faces")
    for i in range(3):
        feed(c, ("xray", g, dict(result), None))
        c.clock[0] += 3.1
        c.tick()
    assert len(c.calls) == 3 and c._analysing is None and c.captures == [None]
    assert len(c.last_people) == 2 and len(c.timings) == 1


def test_progressive_no_faces_is_complete_even_if_gallery_grows(progressive):
    c = progressive
    g = c.press(gallery_queued=0)
    feed(c, ("xray", g, _answer(0, queued=5), None))
    assert c.overlay.view == "strip" and c._analysing is None and len(c.calls) == 1


@pytest.mark.parametrize("queued", [0, 2])
def test_guest_cast_after_eight_seconds_updates_the_same_panel(progressive, queued):
    # Local 2: CB1, Windows server, Screen capture. The initial panel was
    # usable, but the fourth guest was added ten seconds after the response.
    c = progressive
    g = c.press()
    c._session_deadline = 130.0
    c.clock[0] = 106.0
    feed(c, ("xray", g, _answer(3, unknown=1, queued=queued), None))
    c.clock[0] = 106.3
    c.tick()
    panel = c.overlay
    assert len(c.last_people) == 3
    c.clock[0] = 116.0
    c.tick()
    assert len(c.calls) == 1 and c._analysing is not None
    feed(c, ("session", 1, dict(_answer(ready=8), crew=CREW), None))
    if queued:
        feed(c, ("gallery", g, {"gallery_ready": 8, "gallery_queued": 0}, None))
    feed(c, ("xray", g, _answer(4, ready=8), None))
    assert c.overlay is panel and len(c.last_people) == 4
    assert c._analysing is None and len(c.timings) == 1
    assert c.captures == [None] and [x[0] for x in c.calls].count("xray") == 2


@pytest.mark.parametrize("queued", [0, 1])
@pytest.mark.parametrize("finish", ["success", "failed", "show", "cancel", "timeout"])
def test_session_recovery_keeps_one_bounded_wait(progressive, session, queued, finish):
    c = progressive
    g = c.press()
    c._session_deadline = 102.0
    feed(c, ("xray", g, _answer(2, unknown=1, queued=queued), None))
    c.clock[0] = c._analysing["next_at"]  # failure already queued at the cutoff
    failed = ("session", 1, None, c.api.ApiError("x", refused=True))
    feed(c, failed)
    assert c._session_retried and c._session_pending
    assert c._analysing["next_at"] == c._session_deadline > c.clock[0]
    assert [r[0] for r in c.calls] == ["xray", "session"]
    if finish == "show":
        c._show_now(g)
    elif finish == "cancel":
        c.close_overlay()
    elif finish == "failed":
        feed(c, failed)
        assert not c._session_pending
        if queued:
            assert c._analysing["next_at"] <= c.clock[0] + c.LEGACY_EVERY
        else:
            assert c._analysing is None
        return
    elif finish == "timeout":
        c.clock[0] = c._session_deadline + .1
        c.tick()
        assert (c.calls[-1][0] == "xray") if queued else c._analysing is None
        return
    c.clock[0] += 2
    feed(c, ("session", 1, dict(_answer(ready=8), crew=CREW), None))
    if finish == "success":
        if queued:
            feed(c, ("gallery", g, {"gallery_ready": 8, "gallery_queued": 0}, None))
        assert c.calls[-1][0] == "xray" and c.calls[-1][2] is c.calls[0][2]
        feed(c, ("xray", g, _answer(3, ready=8), None))
        assert len(c.last_people) == 3 and len(c.timings) == 1
    else:
        assert len(c.calls) == 2
    assert c._analysing is None and len(c.captures) == 1


def test_wait_for_guest_cast_still_has_a_deadline(progressive):
    c = progressive
    g = c.press()
    c._session_deadline = 130.0
    feed(c, ("xray", g, _answer(3, unknown=1), None))
    c.clock[0] = 100.3
    c.tick()
    c.clock[0] = 130.1
    c.tick()
    assert len(c.last_people) == 3 and c._analysing is None and len(c.calls) == 1
    feed(c, ("session", 1, dict(_answer(ready=8), crew=CREW), None))
    assert len(c.calls) == 1 and len(c.timings) == 1


def test_progressive_slow_guest_credits_keep_the_final_pass(progressive):
    c = progressive
    g = c.press()
    feed(c, ("xray", g, _answer(3, unknown=1, queued=5), None))
    for seconds in (3.1, 6.2, 7.5):
        c.clock[0] = 100 + seconds
        c.tick()
    assert len(c.calls) == 1 and len(c.last_people) == 3
    feed(c, ("session", 1, dict(_answer(ready=8), crew=CREW), None),
         ("gallery", g, {"gallery_ready": 8, "gallery_queued": 0}, None),
         ("xray", g, _answer(4, ready=8), None))
    assert len(c.last_people) == 4 and c._analysing is None
    assert [x[0] for x in c.calls] == ["xray", "gallery", "xray"]


@pytest.mark.parametrize("step, steps, video, text", [
    (("reading", 0, 0), 1, False, "Reading picture\u2026"),
    (("reading", 0, 0), 1, True, "Reading frame from video file\u2026"),
    (("detecting", 0, 0), 2, False, "2/2 Finding faces\u2026"),
    (("matching", 0, 3), 1, False, "Matching faces \u00b7 1 of 3"),
    (("done", 3, 3), 1, False, "Matching faces \u00b7 3 of 3"),
    (("matching", 0, 0), 1, False, None),
])
def test_the_status_line_says_the_engines_real_step(service, step, steps, video, text):
    c = service
    state = {"generation": 4, "steps": steps, "endpoint": "/api/v1/xray/video" if video else "/api/v1/xray/frame"}
    c._progress = {"generation": 4, "step": step}
    assert c._match_text(state) == text


def test_x_ray_never_uses_kodi_toasts():
    root = os.path.join(os.path.dirname(__file__), "..", "script.kodi.xray")
    for folder, _dirs, files in os.walk(root):
        for name in files:
            if name.endswith(".py"):
                text = open(os.path.join(folder, name), encoding="utf-8").read()
                assert ".notification(" not in text and "Notification(" not in text, name


def test_open_panel_waits_in_short_slices_so_keys_land_sooner(controller):
    waits = []

    class Monitor:
        def waitForAbort(self, seconds):
            waits.append(seconds)
            return False

    assert controller._wait(Monitor(), False) is False and waits == [0.025] * 4
    waits.clear()
    assert controller._wait(Monitor(), True) is False and waits == [0.02] * 2  # a step every 40 ms
    waits.clear()
    asked = []
    # A press (or an answer) cuts the wait at the next slice.
    assert controller._wait(Monitor(), False, lambda: asked.append(1) or len(asked) == 2) is False
    assert waits == [0.025] * 2


# -- storage: clear saved data / remove the engine -----------------------------------

def test_service_stops_the_engine_then_deletes_and_answers(service, controller, kodi, monkeypatch, tmp_path):
    maintenance = importlib.import_module("resources.lib.maintenance")
    monkeypatch.setattr(maintenance, "_base", lambda: str(tmp_path))
    for folder in ("engine-data", "portraits", "engine/xray-engine"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "f.bin").write_bytes(b"x" * 2048)
    assert maintenance.size("clear_data") == 4096 and maintenance.size("remove_engine") == 2048
    assert "Internal engine 2 KB" in maintenance.summary()
    order = []
    monkeypatch.setattr(controller.ENGINE, "stop", lambda wait=0.5: order.append("stop"), raising=False)
    real = maintenance.perform
    monkeypatch.setattr(maintenance, "perform", lambda action: (order.append(action), real(action))[1])
    service._cast_cache = {"k": {}}
    controller.HOME.setProperty("XRay.Maintenance", "clear_data")
    service.tick()
    assert order[:2] == ["stop", "clear_data"]
    assert not (tmp_path / "engine-data").exists() and not (tmp_path / "portraits").exists()
    assert (tmp_path / "engine").exists() and "_cast_cache" not in service.__dict__
    assert controller.HOME.getProperty("XRay.MaintenanceDone") == "clear_data"
    controller.HOME.setProperty("XRay.Maintenance", "remove_engine")
    service.tick()
    assert not (tmp_path / "engine").exists()


def test_engine_removal_retires_runtime_and_its_notice(service, controller, monkeypatch):
    home = importlib.import_module("resources.lib.home")
    maintenance = importlib.import_module("resources.lib.maintenance")
    monkeypatch.setattr(maintenance, "perform", lambda _: [])
    model_checks = []
    monkeypatch.setattr(service, "_thread", lambda run, name: model_checks.append(run)
                        if name == "kodi-xray-models" else None)
    monkeypatch.setattr(home, "_health", lambda _: True)

    def stop(wait=2):
        service.engine.serial += 1
        service.engine.alive = False

    monkeypatch.setattr(service.engine, "stop", stop)
    assert service.start_engine()
    feed(service, ready(service))
    assert service.engine_live and service.engine_idle_at is not None
    service._tell("Unrelated notice")
    service._engine_failed("Previous engine error")
    service.home.setProperty("XRay.EngineModels", "missing")
    service.home.setProperty("XRay.EngineIdle", "true")
    service.engine_wait_failed = service.retry_pending = True
    cool_down_over(service)
    service.next_ping = 0
    service.home.setProperty("XRay.Maintenance", "remove_engine")
    service.tick()
    model_checks.pop()()  # a health check from before removal returns late
    service.tick()
    assert service.home.getProperty(maintenance.DONE) == "remove_engine"
    assert service.engine.starts == 1 and service.engine_failures == 0
    assert not (service.engine_live or service.engine_starting or service.engine_wait_failed or service.retry_pending)
    assert service.engine_idle_at is None and service.engine_signature is None
    assert all(not service.home.getProperty("XRay." + prop) for prop in (
        "EngineStartError", "EngineModels", "EngineIdle"))
    assert service._later_engine is None and service._later == "Unrelated notice"

    service.engine.error = "The port is used by another program"
    assert not service.start_engine()
    assert "port is in use" in service.home.getProperty("XRay.EngineStartError")
    assert "port is in use" in service._later_engine


def _menu(kodi, monkeypatch, tmp_path, service_running, answer=None, abort_after=None):
    """maintenance.run with one shared home window; the "service" answers through `answer`."""
    maintenance = importlib.import_module("resources.lib.maintenance")
    engine = importlib.import_module("resources.lib.engine")
    monkeypatch.setattr(maintenance, "_base", lambda: str(tmp_path))
    (tmp_path / "engine-data").mkdir()
    (tmp_path / "engine-data" / "xray.db").write_bytes(b"x" * 2048)
    home = sys.modules["xbmcgui"].Window()
    monkeypatch.setattr(sys.modules["xbmcgui"], "Window", lambda *_: home)
    if service_running:
        home.setProperty("XRay.Service", "true")
    sys.modules["xbmcgui"].Dialog.yesno = lambda *_a: True
    waits = []

    class Monitor:
        def waitForAbort(self, _seconds):
            waits.append(_seconds)
            if answer is not None and len(waits) == 3:
                home.clearProperty(maintenance.PROPERTY)  # taken
                home.setProperty(maintenance.DONE, answer)
            return abort_after is not None and len(waits) >= abort_after

        def abortRequested(self):
            return abort_after is not None and len(waits) >= abort_after

    monkeypatch.setattr(engine, "MONITOR", Monitor())
    killed = []
    monkeypatch.setattr(engine, "kill_stale_engines", lambda *a: killed.append(a))
    return maintenance, home, killed


def test_a_busy_service_keeps_the_deletion_and_the_menu_never_deletes_a_live_database(
        kodi, monkeypatch, tmp_path):
    """Review #1: after 15 s without an answer the menu deleted the files itself, while the
    service still ran the engine on that database."""
    maintenance, home, killed = _menu(kodi, monkeypatch, tmp_path, service_running=True)
    assert maintenance.run("clear_data") is False
    assert (tmp_path / "engine-data" / "xray.db").exists() and not killed
    assert home.getProperty(maintenance.PROPERTY) == ""  # withdrawn: it never runs later by surprise
    assert kodi.oks and "nothing was deleted" in kodi.oks[-1]


def test_kodi_stopping_during_the_wait_is_not_reported_as_done(kodi, monkeypatch, tmp_path):
    maintenance, _home, _killed = _menu(kodi, monkeypatch, tmp_path, service_running=True, abort_after=2)
    assert maintenance.run("clear_data") is False
    assert (tmp_path / "engine-data" / "xray.db").exists() and not kodi.oks


def test_the_menu_hears_whether_the_service_deleted_everything(kodi, monkeypatch, tmp_path):
    maintenance, _home, _ = _menu(kodi, monkeypatch, tmp_path, service_running=True, answer="clear_data:failed")
    assert maintenance.run("clear_data") is False and "in use" in kodi.oks[-1]
    kodi.oks.clear()
    import shutil
    shutil.rmtree(tmp_path / "engine-data")
    maintenance, _home, _ = _menu(kodi, monkeypatch, tmp_path, service_running=True, answer="clear_data")
    assert maintenance.run("clear_data") is True and not kodi.oks


def test_without_a_service_the_menu_ends_a_stale_engine_then_deletes(kodi, monkeypatch, tmp_path):
    maintenance, _home, killed = _menu(kodi, monkeypatch, tmp_path, service_running=False)
    assert maintenance.run("clear_data") is True
    assert killed and not (tmp_path / "engine-data").exists()


def test_the_service_answers_failed_when_files_stay(service, controller, kodi, monkeypatch, tmp_path):
    maintenance = importlib.import_module("resources.lib.maintenance")
    monkeypatch.setattr(maintenance, "_base", lambda: str(tmp_path))
    monkeypatch.setattr(maintenance.shutil, "rmtree", lambda *_a, **_k: None)  # a file in use (Windows)
    (tmp_path / "engine-data").mkdir()
    controller.HOME.setProperty("XRay.Maintenance", "clear_data")
    service.tick()
    assert controller.HOME.getProperty("XRay.MaintenanceDone") == "clear_data:failed"


# -- automatic engine update -------------------------------------------------------

def test_engine_updates_itself_while_nothing_plays_and_restarts_after(service, controller, kodi, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(service, "engine_mode", lambda: "internal")
    monkeypatch.setattr(controller, "installed_version", lambda: "engine-v8")
    playing = [None]
    monkeypatch.setattr(controller, "active_video_player_id", lambda: playing[0])
    calls = []

    def fake_download(progress, force=False, before_swap=None):
        calls.append(1)
        return "installed", "Updated"
    monkeypatch.setattr(controller, "download_engine", fake_download)

    class Now:
        def __init__(self, target, name=None, daemon=None):
            self.target = target
        def start(self):
            self.target()
        def is_alive(self):
            return False
    monkeypatch.setattr(controller.threading, "Thread", Now)
    service._engine_update_tick()
    assert calls == []  # not before 2 minutes
    clock[0] += 121
    playing[0] = 1
    service._engine_update_tick()
    assert calls == []  # never while something plays
    clock[0] += 601
    playing[0] = None
    service._engine_update_tick()
    assert calls == [1]
    controller.HOME.clearProperty("XRay.RestartEngine")
    playing[0] = 1
    service._engine_update_tick()
    assert controller.HOME.getProperty("XRay.RestartEngine") != "true"  # waits for playback to end
    playing[0] = None
    service._engine_update_tick()
    assert controller.HOME.getProperty("XRay.RestartEngine") == "true"
    clock[0] += 3600
    service._engine_update_tick()
    assert calls == [1]  # once a day
    kodi.settings["auto_update_engine"] = "false"
    clock[0] += 24 * 3600
    service._engine_update_tick()
    assert calls == [1]  # setting off


def test_x_ray_key_press_that_resumed_the_panel_does_not_capture_again(service, controller, monkeypatch):
    triggered = []
    monkeypatch.setattr(service, "manual_trigger", lambda: triggered.append(1))
    controller.HOME.setProperty("XRay.ResumedAt", repr(controller.time.time()))
    controller.HOME.setProperty("XRay.Manual", "true")
    service.tick()
    assert triggered == [] and controller.HOME.getProperty("XRay.Manual") != "true"
    controller.HOME.setProperty("XRay.ResumedAt", repr(controller.time.time() - 5))
    controller.HOME.setProperty("XRay.Manual", "true")
    service.tick()
    assert triggered == [1]


# -- X-Ray Info: the setting, its Open button and Known For titles --------------------

def test_info_first_follows_the_setting_and_the_video_source(service, kodi):
    c = service
    c.source = "local"
    assert not c.info_first()  # default Off
    kodi.settings["info_first"] = "local"
    assert c.info_first()
    c.source = "plugin.video.pov"
    assert not c.info_first()
    kodi.settings["info_first"] = "always"
    assert c.info_first()


def test_info_open_button_names_the_person_page_or_says_it_is_missing(service, kodi):
    c = service
    c.source = "local"
    kodi.settings["person_page"] = "pov"
    assert c.info_open_button() == ("POV Not Installed", False) and not c.titles_open()
    kodi.true.add("System.HasAddon(plugin.video.pov)")
    assert c.info_open_button() == ("Open in POV", True) and c.titles_open()
    kodi.settings["person_page"] = "auto"
    kodi.settings["person_page_local"] = "library"
    assert c.info_open_button() == ("Your Films", True) and c.titles_open()
    kodi.settings["person_page_local"] = "none"
    assert c.info_open_button() is None and not c.titles_open()
    kodi.settings["person_page_local"] = "umbrella"
    kodi.true.add("System.HasAddon(plugin.video.umbrella)")
    assert c.info_open_button() == ("Open in Umbrella", True) and not c.titles_open()  # no title page known


def test_known_for_title_opens_the_extras_page_of_the_chosen_add_on(service, kodi, monkeypatch):
    c = service
    c.source = "local"
    ran, opened = [], []
    monkeypatch.setattr(sys.modules["xbmc"], "executebuiltin", lambda command, *_: ran.append(command))
    monkeypatch.setattr(c, "_open_videos", lambda url, prefix: opened.append(url))
    kodi.true.update({"System.HasAddon(plugin.video.pov)", "System.HasAddon(plugin.video.fen)",
                      "System.HasAddon(plugin.video.themoviedb.helper)"})
    kodi.settings["person_page"] = "pov"
    c.open_title("movie", 76203, "12 Years a Slave", 2013)
    c.open_title("tv", 4, "The Shadow Line", 2011)
    assert ran[0] == ("RunPlugin(plugin://plugin.video.pov/?mode=extras_menu_choice&mediatype=movie"
                      "&media_type=movie&tmdb_id=76203)")
    assert "mediatype=tvshow" in ran[1] and "tmdb_id=4" in ran[1]
    kodi.settings["person_page"] = "fen"
    c.open_title("movie", 1, "A", 2000)
    assert ran[2].startswith("RunPlugin(plugin://plugin.video.fen/?mode=extras_menu_choice")
    kodi.settings["person_page"] = "tmdbhelper"
    c.open_title("tv", 4, "The Shadow Line", 2011)
    assert opened == ["plugin://plugin.video.themoviedb.helper/?info=details&tmdb_type=tv&tmdb_id=4"]
    kodi.settings["person_page"] = "library"
    c.open_title("movie", 76203, "12 Years a Slave", 2013)
    assert c.told == ["12 Years a Slave isn\u2019t in your library"] and kodi.toasts == []


def test_person_info_asks_the_engine_without_the_title_playing(service, kodi, monkeypatch):
    c = service
    asked = []

    class Api:
        def __init__(self, *_):
            pass

        def get(self, path):
            asked.append(path)
            return {"name": "Chiwetel Ejiofor"}

    controller = sys.modules["resources.lib.controller"]
    monkeypatch.setattr(controller, "XRayApi", Api)
    c.last_payload = {"media": {"media_type": "movie", "unique_ids": {"tmdb": "286217"}}}
    c.engine_live = True
    assert c.load_person_info("tmdb:5294", "Chiwetel Ejiofor") == {"name": "Chiwetel Ejiofor"}
    assert asked == ["/api/v1/people/tmdb:5294/info?name=Chiwetel+Ejiofor&exclude=movie%3A286217"]
    monkeypatch.setattr(controller, "release_date", lambda: ("2015-10-02", False))
    assert c.load_person_info("tmdb:5294", "Chiwetel Ejiofor") == {
        "name": "Chiwetel Ejiofor", "released": "2015-10-02", "episode": False}

    class Old(Api):
        def get(self, path):
            raise controller.ApiError("not found", status=404, kind="http")

    monkeypatch.setattr(controller, "XRayApi", Old)
    assert c.load_person_info(None, "Someone") is None  # an older engine: the card still opens


def test_highest_engine_number_wins_over_list_order(kodi, monkeypatch):
    """GitHub lists releases by tag name, so engine-v10 can come after engine-v9 and engine-v2."""
    engine = importlib.import_module("resources.lib.engine")
    asset = "xray-engine-linux-x86_64.tar.gz"
    assets = [{"name": asset, "browser_download_url": "a"}, {"name": asset + ".sha256", "browser_download_url": "s"}]
    releases = [{"tag_name": "engine-v9", "assets": assets}, {"tag_name": "engine-v2", "assets": assets},
                {"tag_name": "engine-v10", "assets": assets}, {"tag_name": "engine-v11", "assets": assets[:1]}]

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(engine.urllib.request, "urlopen", lambda *_a, **_k: Response(json.dumps(releases).encode()))
    assert engine.latest_release(asset)[0] == "engine-v10"


def test_settings_saved_after_kodi_started_reach_the_panel(service, kodi, monkeypatch):
    """Kodi's Addon object keeps the values it was made with (seen on CB1, 2026-12-11): the
    service made its own at start, so "Show X-Ray Info first: Always" chosen later never reached
    the panel and OK still opened POV. settings() must read a fresh one."""
    xbmcaddon = sys.modules["xbmcaddon"]
    live = xbmcaddon.Addon

    class Snapshot(live):
        def __init__(self, *_):
            self.values = dict(kodi.settings)

        def getSetting(self, name):
            return self.values.get(name, "")

    monkeypatch.setattr(xbmcaddon, "Addon", Snapshot)
    c = service
    c.addon = Snapshot()  # made at service start, before the choice
    kodi.settings["info_first"] = "always"  # saved in Settings afterwards
    kodi.settings["person_page"] = "library"
    settings = c.settings()
    assert settings["info_first"] is True
    assert settings["person_page"] == "library"


@pytest.fixture
def updater(kodi, monkeypatch):
    """Check for Updates with Kodi's dialogs, builtins and JSON-RPC recorded."""
    updates = importlib.import_module("resources.lib.updates")
    seen = {"ok": [], "builtins": [], "served": b"", "mode": 0, "viewer": [], "log": CHANGELOG}
    xbmc, xbmcgui, xbmcaddon = (sys.modules[n] for n in ("xbmc", "xbmcgui", "xbmcaddon"))
    monkeypatch.setattr(xbmcgui.Dialog, "ok", lambda self, _h, text: seen["ok"].append(text), raising=False)
    monkeypatch.setattr(xbmcgui.Dialog, "textviewer", lambda self, head, text: seen["viewer"].append((head, text)),
                        raising=False)
    monkeypatch.setattr(xbmc, "executebuiltin", lambda command, *_: seen["builtins"].append(command))
    monkeypatch.setattr(xbmc, "executeJSONRPC",
                        lambda *_: json.dumps({"result": {"value": seen["mode"]}}))
    monkeypatch.setattr(xbmcaddon.Addon, "getAddonInfo",
                        lambda self, key: "0.9.14" if key == "version" else ADDON_DIR if key == "path" else "",
                        raising=False)

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def urlopen(request, timeout=0):
        assert request.full_url in (updates.ADDONS_XML, updates.CHANGELOG_URL) and timeout
        if seen["served"] is None or (request.full_url == updates.CHANGELOG_URL and seen["log"] is None):
            raise OSError("offline")
        return Response(seen["served"] if request.full_url == updates.ADDONS_XML else seen["log"].encode())

    monkeypatch.setattr(updates.urllib.request, "urlopen", urlopen)
    kodi.true.add("System.HasAddon(repository.kodi-xray)")
    seen["updates"] = updates
    return seen


def served(version):
    return ('<?xml version="1.0"?><addons><addon id="repository.kodi-xray" version="1.0.1"/>'
            '<addon id="script.kodi.xray" name="Kodi X-Ray" version="{}"/></addons>'.format(version)).encode()


ADDON_DIR = os.path.join(os.path.dirname(__file__), os.pardir, "script.kodi.xray")
CHANGELOG = """# Changelog

Intro.

## Add-on 0.10.0, engine 20

- **Big change.** Wrapped
  on two lines, with *Italic* and `code`.

## Windows server 9

- Server note.

## Add-on 0.9.15

- Fifteen.

## Add-on 0.9.14

- Fourteen.
"""


def test_the_add_on_ships_the_changelog_as_released():
    """Owner, 2026-12-12: the changelog in the add-on too; changelog.txt is CHANGELOG.md."""
    root = os.path.join(os.path.dirname(__file__), os.pardir, os.pardir)
    with open(os.path.join(root, "CHANGELOG.md"), encoding="utf-8") as md, \
            open(os.path.join(ADDON_DIR, "changelog.txt"), encoding="utf-8") as txt:
        assert md.read() == txt.read(), "copy CHANGELOG.md to kodi-addon/script.kodi.xray/changelog.txt"


def test_changelog_text_for_kodi(updater):
    updates = updater["updates"]
    text = updates.changelog_text(CHANGELOG, newer_than="0.9.14")
    assert text.startswith("[B]Add-on 0.10.0, engine 20[/B]\n\u2022 [B]Big change.[/B] Wrapped on two lines")
    assert "[I]Italic[/I] and code." in text and "Server note." in text and "Fifteen." in text
    assert "Fourteen" not in text and "Intro" not in text
    assert "Fourteen" in updates.changelog_text(CHANGELOG)
    # up to date with 0.9.15: nothing of 0.10.0 (CB1, 2026-12-12: newer files copied by hand
    # under an older addon.xml showed the next version's news as "up to date")
    upto = updates.changelog_text(CHANGELOG, up_to="0.9.15")
    assert upto.startswith("[B]Add-on 0.9.15[/B]") and "Fourteen." in upto and "Big change" not in upto


def test_check_for_updates_up_to_date_shows_the_changelog(updater, monkeypatch):
    updater["served"] = served("0.9.14")
    monkeypatch.setattr(updater["updates"], "local_changelog", lambda: CHANGELOG)  # the add-on's own copy
    assert updater["updates"].run() is False
    head, text = updater["viewer"][0]
    assert "0.9.14 is up to date" in head and "Changelog" in head
    assert text.startswith("[B]Add-on 0.9.14[/B]") and "Big change" not in text  # nothing newer than installed
    assert updater["ok"] == [] and updater["builtins"] == []
    updater["served"] = served("0.9.9")  # an older listing (Kodi's cache, a slow CDN) is never a "downgrade"
    assert updater["updates"].run() is False and updater["builtins"] == []


def test_check_for_updates_lets_kodi_install_a_newer_version(updater):
    updater["served"] = served("0.9.15")
    assert updater["updates"].run() is True  # the menu closes while Kodi replaces the add-on
    assert updater["builtins"] == ["UpdateAddonRepos"]
    assert "0.9.15 is available (you have 0.9.14)" in updater["ok"][0] and "normally installs it" in updater["ok"][0] and "choose Update" in updater["ok"][0]
    head, text = updater["viewer"][0]  # what changed since the installed version, from GitHub
    assert head == "Kodi X-Ray 0.9.15 \u00b7 What\u2019s New"
    assert "Fifteen." in text and "Big change." in text and "Fourteen" not in text


def test_the_shipped_changelog_reads_from_its_own_version(updater):
    updates = updater["updates"]
    text = updates.changelog_text(updates.local_changelog(), up_to="1.0.7")
    assert text.startswith("[B]Add-on 1.0.7")


def test_check_for_updates_without_github_shows_the_add_ons_own_changelog(updater):
    updater["served"], updater["log"] = served("9.0"), None
    assert updater["updates"].run() is True and updater["builtins"] == ["UpdateAddonRepos"]
    import re

    shipped = re.search(r'id="script.kodi.xray"[^>]*version="([^"]+)"',
                        open(os.path.join(os.path.dirname(__file__), "..", "script.kodi.xray", "addon.xml"),
                             encoding="utf-8").read()).group(1)
    assert updater["viewer"][0][1].startswith("[B]Add-on {}".format(shipped))


def test_an_opening_paragraph_of_two_lines_is_shown_and_ours_stays_on_one(updater):
    """Up to 1.5.0 a second line stopped Check for Updates, and those versions read the newest changelog."""
    updates = updater["updates"]
    shown = updates.changelog_text("## Add-on 9.0\n\nFirst line\nand its end.\n\n- One\n  more\n- **Two**\n")
    assert shown == "[B]Add-on 9.0[/B]\nFirst line and its end.\n\u2022 One more\n\u2022 [B]Two[/B]"
    for _heading, version, lines in updates.changelog_sections(updates.local_changelog()):
        opening = [line for line in "\n".join(lines).split("\n- ")[0].splitlines() if line.strip()]
        assert len(opening) <= 1 or not version


def test_check_for_updates_with_notify_only_says_where_to_update(updater):
    updater["served"], updater["mode"] = served("0.10.0"), 1  # 0.10 is newer than 0.9.14
    assert updater["updates"].run() is True and updater["builtins"] == ["UpdateAddonRepos"]
    assert "choose Update" in updater["ok"][0]


def test_check_for_updates_without_the_repository_or_internet(updater, kodi):
    kodi.true.discard("System.HasAddon(repository.kodi-xray)")
    updater["served"] = served("0.9.15")
    assert updater["updates"].run() is False and updater["builtins"] == []
    assert "Install the Kodi X-Ray Repository" in updater["ok"][0]
    updater["served"] = None
    assert updater["updates"].run() is False and "Can\u2019t reach the update server" in updater["ok"][1]


def test_picture_source_choices_and_help(kodi):
    home = importlib.import_module("resources.lib.home")
    resources = Path(home.__file__).parents[1]
    setting = ElementTree.parse(resources / "settings.xml").find(".//setting[@id='frame_source']")
    assert setting.findtext("default") == "auto"
    options = setting.findall("./constraints/options/option")
    assert [option.text for option in options] == ["screen", "file", "auto"]
    for catalog in (resources / "language").glob("*/strings.po"):
        strings = catalog.read_text(encoding="utf-8")
        for option in options:
            entry = 'msgctxt "#{}"\nmsgid "{}"'.format(option.get("label"), home.PICTURE_SOURCES[option.text])
            assert strings.count(entry) == 1
    text = home.HELP.format(key="F4")
    assert "Automatic tries Screen capture first, including with MediaCodec (Surface). If capture is unavailable, X-Ray tries Video file." in text
    assert "choose Screen capture or Video file in Settings → Playback → Picture source." in text


class _HomeRow:
    def __init__(self, label, detail):
        self.label, self.detail = label, detail

    def setArt(self, _art):
        pass


def _completed_setup(folder):
    profile = importlib.import_module("resources.lib.setup_profile")
    with profile.profile_lock(folder):
        profile.write_profile(folder, profile.Profile(profile.Stage.COMPLETE, len(profile.FRESH_DEFAULTS)))


@pytest.mark.parametrize("source, expected", [
    ("auto", "Automatic"), ("file", "Video file"), ("screen", "Screen capture"), ("video", "Screen capture"),
])
def test_finish_setup_reviews_saved_source_and_reopens_on_status(kodi, service, monkeypatch, tmp_path, source, expected):
    home = importlib.import_module("resources.lib.home")
    wizard = importlib.import_module("resources.lib.first_setup")
    setup = importlib.import_module("resources.lib.first_run")
    window = service.home
    binary = tmp_path / "engine"
    binary.touch()
    kodi.settings.update(engine_mode="internal", engine_path=str(binary), frame_source=source,
                         tmdb_token="saved-key", shortcut_keys="colours")
    window.setProperty("XRay.Service", "true")
    window.setProperty("XRay.EngineIdle", "true")
    window.setProperty("XRay.EngineModels", "ok")
    monkeypatch.setattr(setup, "internal_usable", lambda _: True)
    monkeypatch.setattr(wizard.engine, "internal_supported", lambda: True)
    monkeypatch.setattr(home, "internal_supported", lambda: True)
    monkeypatch.setattr(wizard.engine, "engine_version_number", lambda _: 24)
    monkeypatch.setattr(home, "engine_version_number", lambda _: 24)
    monkeypatch.setattr(home.xbmcgui, "Window", lambda *_: window)
    monkeypatch.setattr(wizard, "current_key", lambda: "F7")
    monkeypatch.setattr(home, "current_key", lambda: "F7")
    monkeypatch.setattr(home.maintenance, "summary", lambda: "")
    monkeypatch.setattr(home.urllib.request, "urlopen", lambda *_a, **_k: pytest.fail("unexpected network call"))
    monkeypatch.setattr(wizard, "_hooks", lambda: None)
    keys = []
    monkeypatch.setattr(wizard, "_tmdb_status", lambda token: keys.append(token) or "ok")
    setup.apply_defaults()
    assert setup.setup_progress(step=wizard.Step.REVIEW).step == wizard.Step.REVIEW

    choices = iter([0, 0, 0, -1, -1])
    menus = []

    def select(_dialog, heading, items, *, useDetails, preselect=None):
        assert useDetails
        menus.append((heading, items[0].label))
        if heading == "First Setup · Review":
            assert len(items) == 4 and preselect == 0
            assert [(item.label, item.detail) for item in items] == [
                ("Finish Setup", "X-Ray button · F7"), ("Engine", "Internal engine 24"),
                ("Picture source", expected), ("Shortcut labels", "Colour buttons"),
            ]
        else:
            assert heading == "Kodi X-Ray" and len(items) == 5 and preselect is None
        return next(choices)

    monkeypatch.setattr(home.xbmcgui, "ListItem", _HomeRow, raising=False)
    monkeypatch.setattr(home.xbmcgui.Dialog, "select", select, raising=False)
    home.show()
    home.show()
    assert menus == [("Kodi X-Ray", "Finish Setup"), ("First Setup · Review", "Finish Setup")] + [
        ("Kodi X-Ray", "Status")] * 3
    assert kodi.oks == ["Ready · Internal engine (this device). It starts when you play a video."]
    assert keys == ["saved-key"] and kodi.settings["frame_source"] == source
    assert setup.read_setup_progress().stage == wizard.Stage.COMPLETE
    assert window.getProperty("XRay.SetupChanged") == "true"


def test_home_picks_up_phone_completion_before_retrying_setup(kodi, service, monkeypatch):
    home = importlib.import_module("resources.lib.home")
    wizard = importlib.import_module("resources.lib.first_setup")
    setup = importlib.import_module("resources.lib.first_run")
    monkeypatch.setattr(home.xbmcgui, "Window", lambda *_: service.home)
    monkeypatch.setattr(home.xbmcgui, "ListItem", _HomeRow, raising=False)
    monkeypatch.setattr(home, "check", lambda *_: (None, "Ready"))
    monkeypatch.setattr(home, "version_summary", lambda *_: "")
    monkeypatch.setattr(home.maintenance, "summary", lambda: "")
    monkeypatch.setattr(wizard, "_hooks", lambda: None)
    monkeypatch.setattr(wizard.Wizard, "welcome", lambda *_: pytest.fail("phone already completed setup"))
    setup.apply_defaults()
    in_progress = setup.setup_progress()
    assert in_progress.step == wizard.Step.WELCOME

    menus = []

    def select(_dialog, heading, items, *, useDetails):
        assert heading == "Kodi X-Ray" and len(items) == 5 and useDetails
        menus.append(items[0].label)
        if len(menus) == 1:
            # The phone finishes while the native Start page still offers Finish Setup.
            assert setup.setup_progress(verified=True, expected=in_progress).stage == wizard.Stage.COMPLETE
            return 0
        return -1

    monkeypatch.setattr(home.xbmcgui.Dialog, "select", select, raising=False)
    home.show()
    assert menus == ["Finish Setup", "Status"]
    assert service.home.getProperty("XRay.SetupChanged") == "true"


def test_switching_engines_during_native_install_leaves_first_setup_in_progress(
        kodi, service, controller, monkeypatch, tmp_path):
    home = importlib.import_module("resources.lib.home")
    wizard = importlib.import_module("resources.lib.first_setup")
    setup = importlib.import_module("resources.lib.first_run")
    kodi.settings.update(engine_mode="internal", tmdb_token="saved-key")
    service.home.setProperty("XRay.Service", "true")
    binary = tmp_path / "engine"
    monkeypatch.setattr(setup, "internal_usable", lambda _: True)
    monkeypatch.setattr(wizard.engine, "internal_supported", lambda: True)
    monkeypatch.setattr(wizard.engine, "default_engine_path", lambda: str(binary))
    monkeypatch.setattr(home.xbmcgui, "Window", lambda *_: service.home)
    monkeypatch.setattr(home.xbmcgui, "ListItem", _HomeRow, raising=False)
    monkeypatch.setattr(home.maintenance, "summary", lambda: "")
    monkeypatch.setattr(home, "version_summary", lambda *_: "")
    monkeypatch.setattr(wizard, "_hooks", lambda: None)
    monkeypatch.setattr(wizard, "_tmdb_status", lambda token: "ok" if token == "saved-key" else "invalid")

    def install(force):
        assert not force
        binary.touch()
        service.home.setProperty("XRay.EngineModels", "ok")  # old event must not verify the new mode
        kodi.settings.update(engine_mode="external", backend_url="https://srv.invalid:8787")

    monkeypatch.setattr(controller, "install_engine", install)
    setup.apply_defaults()
    checkpoint = setup.setup_progress(step=wizard.Step.INSTALL)
    assert checkpoint.step == wizard.Step.INSTALL
    menus = []

    def select(_dialog, heading, items, *, useDetails, preselect=None):
        assert useDetails
        menus.append((heading, items[0].label))
        return 0 if len(menus) < 3 else -1

    monkeypatch.setattr(home.xbmcgui.Dialog, "select", select, raising=False)
    home.show()
    assert menus[0] == ("Kodi X-Ray", "Finish Setup")
    assert menus[1] == ("First Setup · Internal engine", "Install and check")
    assert menus[-1] == ("Kodi X-Ray", "Finish Setup")
    assert setup.read_setup_progress().stage == wizard.Stage.IN_PROGRESS
    assert not service.home.getProperty("XRay.SetupChanged")


def test_automatic_diagnostics_separate_selected_source_from_actual_timings(kodi, controller):
    diagnostics = controller.diagnostics
    kodi.settings.update(frame_source="auto", engine_mode="external", backend_url="http://example.invalid")
    addon = controller.xbmcaddon.Addon()
    scope = diagnostics._scope(addon, "external")

    def lines():
        return diagnostics._analysis_lines(addon, "external", scope)

    diagnostics.record_analysis(addon, "external", "auto", 999, 999, False)
    assert lines() == ["Picture source · Automatic", "No analysis recorded yet."]
    diagnostics.record_analysis(addon, "external", "screen", 1000, 500, False)
    diagnostics.record_analysis(addon, "external", "file", 9000, 4500, True)
    assert lines()[:2] == ["Picture source · Automatic", "Last used · Video file"]
    assert lines()[-1] == "Median (n=1) · Engine 4.50 s · Panel 9.00 s"
    diagnostics.record_analysis(addon, "external", "screen", 3000, 1500, False)
    assert lines()[:2] == ["Picture source · Automatic", "Last used · Screen capture"]
    assert lines()[-1] == "Median (n=2) · Engine 1.00 s · Panel 2.00 s"
    kodi.settings["frame_source"] = "screen"
    assert lines()[0] == "Picture source · Screen capture" and len(lines()) == 3


def test_start_page_fits_without_scrolling(kodi):
    """Owner, 2026-12-12: Check for Updates made the start page scroll; it keeps five rows."""
    home = importlib.import_module("resources.lib.home")
    rows = home.menu_rows(None, "Ready", "F4", "120 MB", "0.9.16")
    assert len(rows) == home.MENU_ROWS == 5
    assert [r[1] for r in rows] == ["Status", "How to Use X-Ray", "Settings", "Storage", "Check for Updates and See Changelog"]
    assert rows[1][2] == "Press F4 while a video plays." and "0.9.16" in rows[4][2]
    rows = home.menu_rows("key", "Add your TMDb key.", None, "", "0.9.16")
    assert rows[0][:2] == ("setup", "Finish Setup") and "Settings \u2192 Playback" in rows[1][2]


@pytest.mark.parametrize("transition", ["install", "bad_install", "restart", "late", "external", "fallback", "failed"])
def test_only_current_engine_warnings_reach_the_next_dock(service, kodi, controller, monkeypatch, transition):
    c = service
    monkeypatch.setattr(controller, "engine_asset", lambda: "engine.tar.gz")
    missing = transition in ("install", "bad_install", "external", "failed")
    c.engine.error = "X-Ray engine not found: x" if missing else None
    if transition == "fallback":
        monkeypatch.setattr(controller, "internal_usable", lambda *_: False)
    c._tell("Unrelated notice")
    assert c.start_engine() == (not missing and transition != "fallback")
    if transition in ("install", "bad_install"):
        c.engine.error = "The port is used by another program" if transition == "bad_install" else None
        c.home.setProperty("XRay.RestartEngine", "true")
        feed(c)
        if transition == "install":
            feed(c, ready(c))
    elif transition in ("external", "fallback"):
        kodi.settings["engine_mode"] = "external"
        c.settings_changed()
    elif transition in ("restart", "late"):
        feed(c, ready(c, False))
        if transition == "restart":
            assert c.start_engine(force=True)
            feed(c, ready(c))
        else:
            feed(c, ("ping", c.engine.serial, "ok", None))

    c._open_analysing("/api/v1/xray/frame")
    if transition in ("failed", "bad_install"):
        expected = ("Internal engine not installed: open Kodi X-Ray to get it" if transition == "failed" else
                    "Internal engine port is in use: change Local engine port in Settings")
        assert c.overlay.notices == [expected]
        c.close_overlay()
        c._open_analysing("/api/v1/xray/frame")
    assert c.overlay.notices == ["Unrelated notice"]
    if transition == "fallback":
        c.close_overlay()
        kodi.settings["engine_mode"] = "internal"
        c.settings_changed()
        c._open_analysing("/api/v1/xray/frame")
        assert c.overlay.notices[0].startswith("No Internal engine for this device.")


@pytest.mark.parametrize("outcome", ["corrected", "conflict", "unchanged", "normalized", "timeout"])
def test_finish_setup_waits_for_a_corrected_port(service, kodi, monkeypatch, tmp_path, outcome):
    home = importlib.import_module("resources.lib.home")
    binary = tmp_path / "engine"
    binary.touch()
    kodi.settings.update(engine_mode="internal", engine_port="" if outcome == "normalized" else "8789",
                         tmdb_token="key")
    monkeypatch.setattr(home, "internal_supported", lambda: True)
    monkeypatch.setattr(home, "default_engine_path", lambda: str(binary))
    monkeypatch.setattr(home.xbmcgui, "Window", lambda *_: service.home)
    monkeypatch.setattr(home, "_health", lambda url: url.endswith(":8790"))
    service.engine.error = "The port is used by another program"
    assert not service.start_engine()
    failed = (home._internal_config(service.addon), service.home.getProperty("XRay.EngineAttempt"))
    assert home.check(service.addon)[0] == "start_failed"
    if outcome != "unchanged":
        kodi.settings["engine_port"] = "8789" if outcome == "normalized" else "8790"
    waits = []
    clock = [1.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])

    def deliver(seconds):
        waits.append(seconds)
        assert len(waits) == 1
        if outcome == "timeout":
            clock[0] += home.STARTUP_WAIT
            return False
        if outcome == "corrected":
            service.engine.error = None
        service.settings_changed()
        if outcome == "corrected":
            feed(service, ready(service))
        return False

    monkeypatch.setattr(home.MONITOR, "waitForAbort", deliver)
    step, status = home._menu_status(True, failed)[2:]
    assert step == (None if outcome == "corrected" else "start_failed")
    if step == "start_failed":
        assert "port is in use" in status
    assert bool(waits) == (outcome in ("corrected", "conflict", "timeout"))


@pytest.mark.parametrize("settings_row", [0, 2])
def test_home_settings_routes_wait_for_a_delayed_download_from_start_error(
        service, kodi, monkeypatch, tmp_path, settings_row):
    home = importlib.import_module("resources.lib.home")
    binary = tmp_path / "engine"
    binary.touch()
    kodi.settings.update(engine_mode="internal", tmdb_token="key")
    _completed_setup(tmp_path)
    monkeypatch.setattr(sys.modules["resources.lib.first_run"], "internal_usable", lambda *_: True)
    monkeypatch.setattr(home, "internal_supported", lambda: True)
    monkeypatch.setattr(home, "default_engine_path", lambda: str(binary))
    monkeypatch.setattr(home.xbmcgui, "Window", lambda *_: service.home)
    monkeypatch.setattr(home, "_health", lambda _: True)
    monkeypatch.setattr(home, "current_key", lambda: "F4")
    monkeypatch.setattr(home.maintenance, "summary", lambda: "")
    monkeypatch.setattr(home, "version_summary", lambda *_: "")
    service.engine.error = "The port is used by another program"
    assert not service.start_engine()
    events = []
    monkeypatch.setattr(home.xbmcaddon.Addon, "openSettings", lambda _: events.append("closed"), raising=False)

    def wait(_):
        if events[-1] == "closed":
            events.append("download")
            service.home.setProperty("XRay.Downloading", "true")
        else:
            events.append("installed")
            service.engine.error = None
            service.home.setProperty("XRay.RestartEngine", "true")
            feed(service)
            service.home.clearProperty("XRay.Downloading")
        return False

    class Row:
        def __init__(self, label, _status):
            self.label = label

        def setArt(self, _art):
            pass

    def select(_dialog, _heading, items, useDetails):
        events.append(items[0].label)
        return settings_row if len(events) == 1 else -1

    monkeypatch.setattr(home.MONITOR, "waitForAbort", wait)
    monkeypatch.setattr(home.xbmcgui, "ListItem", Row, raising=False)
    monkeypatch.setattr(home.xbmcgui.Dialog, "select", select, raising=False)
    home.show()
    assert events == ["Finish Setup", "closed", "download", "installed", "Status"]


@pytest.mark.parametrize("outcome", ["ready", "switch", "failed", "slow", "abort", "later"])
def test_home_rechecks_delayed_repair_before_showing_menu(service, kodi, controller, monkeypatch, tmp_path, outcome):
    home = importlib.import_module("resources.lib.home")
    binary = tmp_path / "engine"
    _completed_setup(tmp_path)
    kodi.settings.update(tmdb_token="key", frame_source="auto",
                         backend_url="https://example.invalid", linked_key="token")
    monkeypatch.setattr(home, "internal_supported", lambda: True)
    monkeypatch.setattr(sys.modules["resources.lib.first_run"], "internal_usable", lambda *_: True)
    monkeypatch.setattr(home, "engine_asset", lambda: "engine.tar.gz")
    monkeypatch.setattr(home, "default_engine_path", lambda: str(binary))
    monkeypatch.setattr(home.xbmcgui, "Window", lambda *_: service.home)
    monkeypatch.setattr(home, "current_key", lambda: "F4")
    monkeypatch.setattr(home.maintenance, "summary", lambda: "")
    monkeypatch.setattr(home, "version_summary", lambda *_: "")
    monkeypatch.setattr(home.xbmcgui.Dialog, "yesno", lambda *_a, **_kw: outcome != "later", raising=False)
    clock = [0.0]
    answer = [None]
    monkeypatch.setattr(home, "_health", lambda _: answer[0])

    def install(force=False):
        assert not force
        binary.touch()
        service.home.setProperty("XRay.RestartEngine", "true")

    monkeypatch.setattr(controller, "install_engine", install)

    def step(seconds):
        clock[0] += seconds
        if outcome == "abort":
            kodi.aborting = True
            return True
        if service.home.getProperty("XRay.RestartEngine") and (outcome != "failed" or clock[0] >= 2):
            if outcome == "failed":
                service.engine.error = "The port is used by another program"
            feed(service)
        if clock[0] >= 2:
            if outcome == "switch":
                kodi.settings["engine_mode"] = "external"
            elif outcome == "ready":
                feed(service, ready(service))
                answer[0] = True
        return False

    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(home.MONITOR, "waitForAbort", step)
    menus = []

    class Row:
        def __init__(self, label, status):
            self.label, self.status = label, status

        def setArt(self, _art):
            pass

    def select(_dialog, _title, items, useDetails):
        assert len(items) == 5 and useDetails
        menus.append((items[0].label, items[0].status))
        return 0 if len(menus) == 1 else -1

    monkeypatch.setattr(home.xbmcgui, "ListItem", Row, raising=False)
    monkeypatch.setattr(home.xbmcgui.Dialog, "select", select, raising=False)
    home.show()
    assert menus[0][0] == "Finish Setup"
    if outcome == "switch":
        # A repair that switched engines still needs a server connection.
        assert menus[1] == ("Finish Setup", "Test connection") and not kodi.oks
        assert clock[0] >= 2
    elif outcome == "ready":
        assert menus[1] == ("Status", "Ready · Internal engine (this device).")
        assert not kodi.oks
    elif outcome == "abort":
        assert len(menus) == 1 and not kodi.oks
    else:
        assert menus[1][0] == "Finish Setup" and not kodi.oks
        if outcome == "failed":
            assert "port is in use" in menus[1][1]
        elif outcome == "slow":
            assert "Starting the Internal engine" in menus[1][1] and 2 < clock[0] <= 10
        else:
            assert not binary.exists() and clock[0] == 0


# -- free space: X-Ray never fills the device ------------------------------------------

def _free(monkeypatch, left):
    space = importlib.import_module("resources.lib.space")
    monkeypatch.setattr(space, "free", lambda path=None: left)
    return space


def test_an_update_needs_less_spare_room_than_a_first_install():
    """A Sony TV has 622 MB for apps: the 75 MB archive and its 121 MB engine beside the old one fit."""
    space = importlib.import_module("resources.lib.space")
    archive = 75 << 20
    assert space.engine_need(archive) == 3 * archive + space.LOW
    assert space.engine_need(archive, update=True) == 3 * archive + space.LOW // 3


def test_engine_install_is_refused_when_space_is_short(download, monkeypatch):
    _free(monkeypatch, 90 << 20)
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    state, message = download["engine"].download_engine(force=True)
    assert state == "error" and message.startswith("Not enough free space for the Internal engine")
    assert "90 MB is free" in message
    assert (download["live"] / "xray-engine").read_text() == "old"  # the old engine stays
    # No download left behind. The empty lock file stays (1.4.2: a kernel lock, plain file).
    assert sorted(p.name for p in download["live"].parent.iterdir()) == [".install.lock", "xray-engine"]


def test_engine_install_goes_ahead_with_room(download, monkeypatch):
    _free(monkeypatch, 2 << 30)
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    assert download["engine"].download_engine(force=True)[0] == "installed"


def test_short_of_space_the_oldest_portraits_make_room(service, controller, monkeypatch, tmp_path):
    """The photos are a cache: short of space the least recently used go first, one at a time
    until there is room, and the new one is saved as usual."""
    space = _free(monkeypatch, 100 << 20)
    portrait_dir = controller.xbmcvfs.translatePath("special://profile/addon_data/script.kodi.xray/portraits")
    os.makedirs(portrait_dir, exist_ok=True)
    old = []
    for number in range(3):
        path = os.path.join(portrait_dir, "old{}.jpg".format(number))
        open(path, "wb").write(b"x")
        os.utime(path, (1000 + number, 1000 + number))  # old0 is the oldest
        old.append(path)
    removed = []
    real_remove = os.remove

    def remove(path):
        removed.append(os.path.basename(path))
        real_remove(path)
        if len(removed) == 2:  # two photos freed enough
            monkeypatch.setattr(space, "free", lambda path=None: 5 << 30)

    monkeypatch.setattr(controller.os, "remove", remove)
    downloads = []

    class Api:
        def download_portrait(self, actor_id, target):
            downloads.append(actor_id)
            open(target, "wb").write(b"x")

    result = {"people": [{"actor": {"id": 7}}]}
    controller.Controller._add_portraits(Api(), result)
    assert removed == ["old0.jpg", "old1.jpg"]  # oldest first, and only as many as needed
    assert os.path.exists(old[2])
    assert downloads == [7] and result["people"][0]["portrait"].endswith(".jpg")


def test_a_photo_on_the_panel_now_is_never_cleared(service, controller, monkeypatch):
    _free(monkeypatch, 1)  # the device is full for other reasons
    portrait_dir = controller.xbmcvfs.translatePath("special://profile/addon_data/script.kodi.xray/portraits")
    os.makedirs(portrait_dir, exist_ok=True)
    fresh = os.path.join(portrait_dir, "fresh.jpg")
    open(fresh, "wb").write(b"x")
    controller.make_room(portrait_dir)
    assert os.path.exists(fresh)


def test_low_space_warning_comes_once(service, monkeypatch):
    _free(monkeypatch, 100 << 20)
    service._warn_low_space()
    service._warn_low_space()
    warned = [t for t in service.toasts if "Under 300 MB free" in t and "oldest" in t]
    assert len(warned) == 1


def test_no_warning_with_room(service, monkeypatch):
    _free(monkeypatch, 5 << 30)
    service._warn_low_space()
    assert not [t for t in service.toasts if "free" in t]


def test_start_page_shows_free_space(kodi, monkeypatch, tmp_path):
    maintenance = importlib.import_module("resources.lib.maintenance")
    monkeypatch.setattr(maintenance, "_base", lambda: str(tmp_path))
    _free(monkeypatch, int(11.9 * (1 << 30)))
    assert maintenance.summary().endswith("\u00b7 11.9 GB free")
    _free(monkeypatch, 250 << 20)
    assert maintenance.summary().endswith("\u00b7 Only 250 MB free")


@pytest.mark.skipif(os.name == "nt", reason="symlinks need admin rights on Windows")
def test_storage_counts_linked_engine_libraries_once(kodi, monkeypatch, tmp_path):
    """Seen on the start page (2026-12-12): 387 MB for an engine that takes 281 MB."""
    maintenance = importlib.import_module("resources.lib.maintenance")
    monkeypatch.setattr(maintenance, "_base", lambda: str(tmp_path))
    libs = tmp_path / "engine" / "xray-engine"
    libs.mkdir(parents=True)
    (libs / "lib.so").write_bytes(b"x" * 4096)
    os.symlink("lib.so", str(libs / "lib.so.1"))
    assert maintenance.size("remove_engine") == 4096


# -- the panel comes back after a person page in Kodi's library (owner, 2026-12-12) --------

def test_panel_returns_as_it_was_after_the_library_page(service, kodi, monkeypatch):
    c = service
    xbmc = sys.modules["xbmc"]
    snapshot = {"view": "info", "selected": 2}
    restored, shown = [], []

    class Panel:
        def __init__(self):
            self.closed = False

        def snapshot(self):
            return snapshot

        def restore(self, state):
            restored.append(state)

        def close(self):
            self.closed = True

    def show(result):
        shown.append(result)
        c.overlay = Panel()

    c.overlay, c._last_result = Panel(), {"media_key": "movie:1", "people": []}
    monkeypatch.setattr(c, "_show", show)
    c._open_videos("videodb://movies/titles/", "videodb://")
    assert c.overlay is None

    kodi.true |= {"Player.HasVideo", "Window.IsActive(videos)"}
    monkeypatch.setattr(xbmc, "getInfoLabel", lambda label: "videodb://movies/titles/" if label == "Container.FolderPath" else "")
    c._watch_return()
    c._reopen_tick()
    assert c.return_watch["seen"] and not shown

    kodi.true.discard("Window.IsActive(videos)")  # Back from the library
    c._watch_return()
    c._reopen_tick()
    assert not shown  # the video window isn't up yet
    kodi.true.add("Window.IsActive(fullscreenvideo)")
    c._watch_return()
    c._reopen_tick()
    assert shown == [{"media_key": "movie:1", "people": []}] and restored == [snapshot]
    c._watch_return()
    c._reopen_tick()
    assert len(shown) == 1


def test_no_panel_comes_back_once_the_video_plays_on(service, kodi, monkeypatch):
    c = service
    shown = []
    c._reopen = {"result": {"people": []}, "state": {}, "at": 0}
    monkeypatch.setattr(c, "_show", shown.append)
    kodi.true |= {"Player.HasVideo", "Window.IsActive(fullscreenvideo)"}
    kodi.true.discard("Player.Paused")
    c._reopen_tick()
    assert not shown and c._reopen is None


def test_panel_returns_after_a_quick_back_from_the_library(service, kodi, monkeypatch):
    c = service
    shown = []
    c.overlay = type("P", (), {"snapshot": lambda self: {"view": "strip"}, "close": lambda self: None})()
    c._last_result = {"people": []}
    monkeypatch.setattr(c, "_show", lambda result: shown.append(result))
    c._open_videos("videodb://movies/titles/", "videodb://")
    kodi.true.add("Player.HasVideo")
    c._watch_return()  # the Videos window is up (fullscreen video isn't)
    kodi.true.add("Window.IsActive(fullscreenvideo)")  # Back within a second
    c._watch_return()
    c._reopen_tick()
    assert shown == [{"people": []}]


# -- review of 1.0.3: tar names, the Windows swap, the library view by year ---------------

@pytest.mark.parametrize("name", ["xray-engine\\..\\..\\evil.dll", "C:evil.dll", "xray-engine/C:/evil.dll",
                                  "\\\\server\\share\\evil.dll", "/evil.dll", "xray-engine/../../evil.dll"])
def test_archive_with_windows_paths_is_refused(download, name):
    download["archive"] = make_tar([file_member("xray-engine/xray-engine"), file_member(name)])
    state, message = download["engine"].download_engine(force=True)
    assert state == "error" and "unsafe archive" in message
    assert (download["live"] / "xray-engine").read_text() == "old"


@pytest.mark.parametrize("swap_fails", [False, True])
def test_engine_is_ended_before_the_swap_and_started_again(download, monkeypatch, swap_fails):
    """Windows can't rename the folder of a running program: the update ends our engine first,
    and the service starts one again, the new one or (swap failed) the old one."""
    engine = download["engine"]
    order = []
    monkeypatch.setattr(engine, "_release_live_engine", lambda: order.append("ended") or True)
    version = download["live"].parent / "version.txt"
    monkeypatch.setattr(engine, "_ask_restart",
                        lambda: order.append("restart") or order.append(version.read_text() if version.exists() else None))
    real_swap = engine._swap_in

    def swap(*args):
        order.append("swap")
        if swap_fails:
            raise OSError("in use")
        return real_swap(*args)

    monkeypatch.setattr(engine, "_swap_in", swap)
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    state, _message = engine.download_engine(force=True)
    # A good swap restarts once version.txt names the new build; a failed one at once (the old one).
    assert order == ["ended", "swap", "restart", None if swap_fails else "engine-v9"]
    assert state == ("error" if swap_fails else "installed")
    assert (download["live"] / "xray-engine").read_text() == ("old" if swap_fails else "new")


def test_no_restart_asked_when_no_engine_was_ended(download, monkeypatch):
    engine = download["engine"]
    asked = []
    monkeypatch.setattr(engine, "_release_live_engine", lambda: False)
    monkeypatch.setattr(engine, "_ask_restart", lambda: asked.append(True))
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    assert engine.download_engine(force=True)[0] == "installed" and asked == []


@pytest.mark.parametrize("name, windows, unsafe", [
    ("xray-engine/_internal/base_library.zip", True, False),
    ("./xray-engine/xray-engine", True, False),
    ("xray-engine/.. /evil.dll", True, True),
    ("xray-engine/evil.dll.", True, True),
    ("xray-engine/evil.dll ", True, True),
    ("xray-engine/evil.dll.", False, False),  # a legal name on Linux, and it stays inside
    ("xray-engine/..", False, True),
])
def test_unsafe_archive_names(download, monkeypatch, name, windows, unsafe):
    engine = download["engine"]
    monkeypatch.setattr(engine.os, "name", "nt" if windows else "posix")
    assert engine._unsafe_name(name) is unsafe


def test_an_engine_ended_by_its_update_is_not_restarted(service, controller):
    """Asked on all the same: without a word for two minutes the engine stops itself, mid-film."""
    c = service
    c.start_engine()
    feed(c, ("engine", c.engine.serial, True, None))
    starts, c.next_ping, c.engine_restarted_at = c.engine.starts, 0, -1000
    controller.HOME.setProperty("XRay.Downloading", "true")
    c._ping_engine()
    assert c.next_ping > 0
    feed(c, ("ping", c.engine.serial, "down", None))
    assert c.engine.starts == starts and not c.engine_failures


def test_library_title_opens_only_the_matching_year(service, monkeypatch):
    c = service
    controller = importlib.import_module("resources.lib.controller")
    opened = []
    monkeypatch.setattr(c, "_open_videos", lambda url, prefix: opened.append(url))
    monkeypatch.setattr(controller, "json_rpc", lambda method, params: {
        "movies": [{"movieid": 1, "year": 1984}, {"movieid": 2, "year": 2021}]})
    assert c._open_title_in_library("movie", "Dune", 2021) is True
    xsp = json.loads(urllib.parse.unquote(opened[0].split("?xsp=", 1)[1]))
    assert {"field": "year", "operator": "is", "value": ["2021"]} in xsp["rules"]["and"]


def test_colour_buttons_are_the_panels_while_open_or_analysing(service, controller, monkeypatch):
    c = service
    seen = []
    monkeypatch.setattr(controller, "set_panel_keys", seen.append)
    c._panel_keys = None
    c.overlay = None
    controller.HOME.setProperty("XRay.State", "idle")
    c._sync_panel_keys()                      # start: a keymap left behind is removed
    controller.HOME.setProperty("XRay.State", "analyzing")
    c._sync_panel_keys()
    c._sync_panel_keys()                      # no change: no second write
    controller.HOME.setProperty("XRay.State", "ready")
    c.overlay = object()
    c._sync_panel_keys()
    c.overlay = None
    c._sync_panel_keys()
    assert seen == [False, True, False]


def test_the_bar_follows_the_engine_steps_and_then_the_photos(service, kodi, controller, panels, monkeypatch):
    c = service
    clock = [100.0]
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    _press(c, kodi, controller, monkeypatch)
    state = c._analysing
    c._progress = {"generation": state["generation"], "engine": (0.45, 0.71, clock[0]), "portraits": None}
    first = c._bar_fraction(state, clock[0])
    assert first == pytest.approx(0.9 * 0.45)  # the real step, at once
    clock[0] += 60
    assert 0.9 * 0.45 < c._bar_fraction(state, clock[0]) < 0.9 * 0.71 + 1e-9  # never past the step's end
    c._progress["engine"] = (0.15, 0.45, clock[0])  # a late, older answer: the bar never goes back
    assert c._bar_fraction(state, clock[0]) >= 0.9 * 0.45
    c._progress["portraits"] = (1, 2)
    assert c._bar_fraction(state, clock[0]) == pytest.approx(0.95)


def test_start_page_waits_for_the_engine_download_from_settings(kodi, monkeypatch):
    """Owner, 2026-12-12: Download or update Internal engine, pressed in Settings opened from the start
    page, went behind the start page's list. The list comes back only after the download."""
    import resources.lib.home as home

    home_window = home.xbmcgui.Window(10000)
    monkeypatch.setattr(home.xbmcgui, "Window", lambda *_: home_window)
    home_window.setProperty("XRay.Downloading", "true")
    polls = []
    def wait(seconds):
        polls.append(seconds)
        if len(polls) == 3:
            home_window.clearProperty("XRay.Downloading")  # the download ended
        return False
    monkeypatch.setattr(home.MONITOR, "waitForAbort", wait)
    home.wait_for_engine_download()
    assert len(polls) == 3 and not home_window.getProperty("XRay.Downloading")
    polls.clear()
    home.wait_for_engine_download()  # nothing started: gives up after 0.6 s
    assert len(polls) == 6


# -- cache limit in MB (owner, 2026-12-12) ------------------------------------------------------

def test_panel_photos_are_kept_by_size_down_to_90_percent(controller, tmp_path):
    folder = tmp_path / "portraits"
    folder.mkdir()
    old = time.time() - 3600
    for number in range(10):
        path = folder / "{}.jpg".format(number)
        path.write_bytes(b"x" * 1000)
        os.utime(path, (old + number, old + number))  # 0 is the oldest
    controller.prune_portraits(str(folder), 10000)  # at the limit: nothing goes
    assert len(list(folder.iterdir())) == 10
    controller.prune_portraits(str(folder), 9500)  # over: down to 90 % (8550 bytes)
    assert sorted(p.name for p in folder.iterdir()) == ["{}.jpg".format(n) for n in range(2, 10)]


def _cache_api(monkeypatch, controller, answer):
    calls = []

    class Api:
        def __init__(self, *_a):
            pass

        def get(self, path):
            calls.append(("GET", path, None))
            if isinstance(answer, Exception):
                raise answer
            return answer

        def put(self, path, payload):
            calls.append(("PUT", path, payload))
            if isinstance(answer, Exception):
                raise answer
            return dict(answer, limit_mb=min(payload["limit_mb"], answer["max_mb"]))

    monkeypatch.setattr(controller, "XRayApi", Api)
    return calls


def _sync(service):
    service._playing = True
    service.engine_live = True  # an internal engine is asked only while it runs (1.2.0)
    service._cache_sync_tick()
    service.__dict__["_cache_sync"]["thread"].join(2)


def test_a_stopped_internal_engine_is_not_asked_for_the_cache(service, kodi, controller, monkeypatch):
    kodi.settings.update({"engine_mode": "internal", "cache_device_mb": "150"})
    monkeypatch.setattr(service, "engine_mode", lambda: "internal")
    calls = _cache_api(monkeypatch, controller, {"limit_mb": 0, "used_mb": 8, "free_mb": 100, "max_mb": 100})
    service.engine_live = False
    service._cache_sync_tick()
    assert calls == [] and service.__dict__.get("_cache_sync", {}).get("thread") is None


def test_device_cache_goes_to_the_engine_and_comes_back_clamped(service, kodi, controller, monkeypatch):
    kodi.settings.update({"engine_mode": "internal", "cache_device_mb": "150"})
    monkeypatch.setattr(service, "engine_mode", lambda: "internal")
    calls = _cache_api(monkeypatch, controller, {"limit_mb": 0, "used_mb": 8, "free_mb": 100, "max_mb": 100})
    _sync(service)
    assert calls == [("PUT", "/api/v1/cache", {"limit_mb": 135})]  # 10 % stays for the panel's photos
    assert kodi.settings["cache_device_mb"] == "115"  # only 100 MB fit on the engine: the setting says so
    assert service.photo_cache_bytes() == 11 << 20
    service._cache_sync_tick()  # nothing changed: no second request
    assert len(calls) == 1


def test_server_cache_is_read_first_then_sent_when_changed(service, kodi, controller, monkeypatch):
    kodi.settings.update({"engine_mode": "external", "backend_url": "http://srv:8787", "linked_key": "test", "cache_server_mb": "100"})
    monkeypatch.setattr(service, "engine_mode", lambda: "external")
    calls = _cache_api(monkeypatch, controller, {"limit_mb": 150, "used_mb": 8, "free_mb": 9000, "max_mb": 9000})
    _sync(service)
    assert calls == [("GET", "/api/v1/cache", None)] and kodi.settings["cache_server_mb"] == "150"
    service._cache_sync_tick()
    assert len(calls) == 1
    kodi.settings["cache_server_mb"] = "60"  # the user moved the slider
    _sync(service)
    assert calls[-1] == ("PUT", "/api/v1/cache", {"limit_mb": 60}) and kodi.settings["cache_server_mb"] == "60"
    assert service.photo_cache_bytes() == 10 << 20


def test_an_engine_without_the_cache_setting_is_left_alone(service, kodi, controller, monkeypatch):
    kodi.settings.update({"engine_mode": "external", "backend_url": "http://srv:8787", "linked_key": "test", "cache_server_mb": "100"})
    monkeypatch.setattr(service, "engine_mode", lambda: "external")
    calls = _cache_api(monkeypatch, controller, controller.ApiError("backend returned 404", status=404))
    _sync(service)
    service._cache_sync_tick()
    assert len(calls) == 1 and kodi.settings["cache_server_mb"] == "100"
    service.__dict__["_cache_sync"]["next"] = 0  # an hour later: asked again (a server update)
    _sync(service)
    assert len(calls) == 2


def test_a_restarted_engine_is_sent_the_cache_limit_again(service, kodi, controller, monkeypatch):
    """CB1, 1.0.7.1: the add-on started with engine 15 (no cache setting); engine 16 replaced
    it and was never asked."""
    kodi.settings.update({"engine_mode": "internal", "cache_device_mb": "100"})
    monkeypatch.setattr(service, "engine_mode", lambda: "internal")
    calls = _cache_api(monkeypatch, controller, {"limit_mb": 0, "used_mb": 8, "free_mb": 9000, "max_mb": 9000})
    _sync(service)
    service._cache_sync_tick()
    assert len(calls) == 1
    service.engine_restarted_at = 123.0  # a new engine
    _sync(service)
    assert len(calls) == 2 and calls[-1][0] == "PUT"


def test_a_server_limit_above_the_slider_is_brought_down_to_200(service, kodi, controller, monkeypatch):
    kodi.settings.update({"engine_mode": "external", "backend_url": "http://srv:8787", "linked_key": "test", "cache_server_mb": "100"})
    monkeypatch.setattr(service, "engine_mode", lambda: "external")
    calls = _cache_api(monkeypatch, controller, {"limit_mb": 41000, "used_mb": 8, "free_mb": 41300, "max_mb": 41000})
    _sync(service)
    assert calls == [("GET", "/api/v1/cache", None), ("PUT", "/api/v1/cache", {"limit_mb": 200})]
    assert kodi.settings["cache_server_mb"] == "200"


def test_a_404_from_the_old_engine_does_not_hold_back_the_new_one(service, kodi, controller, monkeypatch):
    """Review #14: engine 15 answered 404 (an hour's backoff); engine 16 replaced it at once and
    must be asked now, not in an hour. The backoff belongs to the engine that answered."""
    kodi.settings.update({"engine_mode": "internal", "cache_device_mb": "100"})
    monkeypatch.setattr(service, "engine_mode", lambda: "internal")
    old = _cache_api(monkeypatch, controller, controller.ApiError("backend returned 404", status=404))
    _sync(service)
    service._cache_sync_tick()
    assert len(old) == 1  # the old engine is left alone
    new = _cache_api(monkeypatch, controller, {"limit_mb": 0, "used_mb": 8, "free_mb": 9000, "max_mb": 9000})
    service.engine_restarted_at = 456.0  # engine 16 started
    _sync(service)
    assert new == [("PUT", "/api/v1/cache", {"limit_mb": 90})]


def test_a_404_from_one_server_does_not_hold_back_another(service, kodi, controller, monkeypatch):
    kodi.settings.update({"engine_mode": "external", "backend_url": "http://old:8787", "linked_key": "test", "cache_server_mb": "100"})
    monkeypatch.setattr(service, "engine_mode", lambda: "external")
    _cache_api(monkeypatch, controller, controller.ApiError("backend returned 404", status=404))
    _sync(service)
    new = _cache_api(monkeypatch, controller, {"limit_mb": 100, "used_mb": 8, "free_mb": 9000, "max_mb": 9000})
    kodi.settings["backend_url"] = "http://new:8787"
    _sync(service)
    assert new == [("GET", "/api/v1/cache", None)]


# -- review #13: no write through an Addon read before a dialog ------------------------------

def _snapshot_addons(kodi, monkeypatch):
    """Kodi's Addon(): a copy of the settings when it was made; setSetting writes that whole copy."""
    class Addon:
        def __init__(self, *_):
            self.copy = dict(kodi.settings)

        def getSetting(self, name):
            return self.copy.get(name, "")

        def setSetting(self, name, value):
            self.copy[name] = value
            kodi.settings.clear()
            kodi.settings.update(self.copy)

        def getAddonInfo(self, _):
            return ""

    monkeypatch.setattr(sys.modules["xbmcaddon"], "Addon", Addon)
    return Addon


def test_saving_the_tmdb_key_keeps_what_the_service_wrote_meanwhile(kodi, monkeypatch):
    Addon = _snapshot_addons(kodi, monkeypatch)
    home = importlib.import_module("resources.lib.home")
    kodi.settings["cache_device_mb"] = "150"
    page = Addon()  # the start page's, made before its menu

    def typed(*_a, **_k):
        kodi.settings["cache_device_mb"] = "115"  # the service clamped it while the dialog was up
        return "my-key"

    monkeypatch.setattr(home.xbmcgui, "ALPHANUM_HIDE_INPUT", 1, raising=False)
    monkeypatch.setattr(home.xbmcgui.Dialog, "input", typed, raising=False)
    assert home.ask_key(page) is True
    assert kodi.settings["tmdb_token"] == "my-key" and kodi.settings["cache_device_mb"] == "115"


def test_assigning_a_panel_key_keeps_what_the_service_wrote_meanwhile(kodi, monkeypatch):
    _snapshot_addons(kodi, monkeypatch)
    keymap = importlib.import_module("resources.lib.keymap")
    kodi.settings["cache_device_mb"] = "150"

    def select(*_a, **_k):
        kodi.settings["cache_device_mb"] = "115"
        return 1  # "No key"

    monkeypatch.setattr(keymap.xbmcgui.Dialog, "select", select, raising=False)
    keymap.assign_panel_key("score")
    assert kodi.settings["cache_device_mb"] == "115" and kodi.settings["score_button"] == ""


def test_idle_ticks_do_not_ask_kodi_what_plays(service, controller, monkeypatch):
    """Review #23: Player.GetActivePlayers ran on every tick (ten a second) for a daily check."""
    asked = []
    monkeypatch.setattr(controller, "active_video_player_id", lambda: asked.append(1))
    for _ in range(50):
        service._engine_update_tick()
    assert asked == []


# -- review #8: one engine install at a time ------------------------------------------------

def test_a_second_install_never_touches_the_first_ones_staging(download, monkeypatch, tmp_path):
    """Settings' download (a script of its own) and the automatic update shared .staging/.old:
    the second wiped the first one's files. Now the second answers busy and touches nothing."""
    engine = download["engine"]
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    staging = tmp_path / "engine" / ".staging"
    staging.mkdir()
    (staging / "half-unpacked").write_text("the first install's")
    held = engine._take_install_lock(str(tmp_path / "engine"))  # the first install holds it
    assert engine.download_engine(force=True)[0] == "busy"
    assert (staging / "half-unpacked").exists()
    assert (tmp_path / "engine" / "xray-engine" / "xray-engine").read_text() == "old"
    engine._release_install_lock(held)
    assert engine.download_engine(force=True)[0] == "installed"
    assert not staging.exists()
    again = engine._take_install_lock(str(tmp_path / "engine"))  # given back
    assert again is not None
    engine._release_install_lock(again)


def test_a_lock_left_by_a_killed_kodi_never_blocks(download, monkeypatch, tmp_path):
    """1.4.2 (review): a kernel lock dies with Kodi. A fresh lock file of a killed install, or of
    an add-on before 1.4.2, blocks neither the repair nor the next install."""
    engine = download["engine"]
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    lock = tmp_path / "engine" / ".install.lock"
    lock.write_text("1234")
    (tmp_path / "engine" / ".staging").mkdir()
    assert engine.repair_engine() == []
    assert not (tmp_path / "engine" / ".staging").exists()
    assert engine.download_engine(force=True)[0] == "installed"


def test_without_fcntl_the_file_lock_still_goes_stale(download, monkeypatch, tmp_path):
    engine = download["engine"]
    lock = str(tmp_path / "engine" / ".install.lock")
    with open(lock, "w") as handle:
        handle.write("1234")
    assert engine._take_file_lock(lock) is None  # held by a live install
    old = time.time() - engine.INSTALL_LOCK_STALE - 5
    os.utime(lock, (old, old))
    taken = engine._take_file_lock(lock)
    assert taken == lock
    engine._release_install_lock(taken)
    assert not os.path.exists(lock)


def test_the_busy_install_leaves_the_running_ones_downloading_flag(dialogs, controller, monkeypatch):
    controller.HOME.setProperty("XRay.Downloading", "true")  # the automatic update runs
    monkeypatch.setattr(controller, "download_engine", lambda *_a, **_k: ("busy", "already"))
    controller.install_engine()
    assert controller.HOME.getProperty("XRay.Downloading") == "true"


def test_the_update_thread_never_writes_kodi_properties(service, controller, kodi, monkeypatch):
    """Review #9: the download thread cleared XRay.Downloading itself, also after the service had
    stopped and let go of HOME. The service's own thread sets and clears it."""
    import threading

    clock = [1000.0]
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(service, "engine_mode", lambda: "internal")
    monkeypatch.setattr(controller, "installed_version", lambda: "engine-v8")
    monkeypatch.setattr(controller, "download_engine", lambda *_a, **_k: ("current", "up to date"))
    writers = []
    real_set, real_clear = controller.HOME.setProperty, controller.HOME.clearProperty
    monkeypatch.setattr(controller.HOME, "setProperty", lambda name, value: (
        writers.append((name, threading.current_thread().name)), real_set(name, value)))
    monkeypatch.setattr(controller.HOME, "clearProperty", lambda name: (
        writers.append((name, threading.current_thread().name)), real_clear(name)))
    service._engine_update_tick()  # the service starts: the first check is 2 minutes later
    clock[0] += 121
    service._engine_update_tick()
    update = service.__dict__["_engine_update"]["thread"]
    update.join(2)
    assert update not in service.workers
    service._engine_update_tick()
    main = threading.current_thread().name
    assert [w for w in writers if w[0] == "XRay.Downloading"] == [("XRay.Downloading", main)] * 2
    assert controller.HOME.getProperty("XRay.Downloading") == ""


@pytest.mark.parametrize("answer, step", [
    ({"status": "ok", "checks": {"db": True, "model": {"ready": True}}}, None),
    ({"status": "ok", "checks": {"db": True, "model": {"ready": False, "error": "model files are missing"}}}, "engine"),
    ({"status": "ok", "checks": {"db": False, "model": {"ready": True}}}, "engine"),
])
def test_the_start_page_says_ready_only_when_faces_can_be_recognised(kodi, monkeypatch, tmp_path, answer, step):
    """Review #21: /health says "ok" without its face models; the page said Ready."""
    home = importlib.import_module("resources.lib.home")

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(home.urllib.request, "urlopen", lambda *_a, **_k: Response(json.dumps(answer).encode()))
    binary = tmp_path / "engine"
    binary.touch()
    monkeypatch.setattr(home, "internal_supported", lambda: True)
    kodi.settings.update({"engine_path": str(binary), "tmdb_token": "t"})
    monkeypatch.setattr(sys.modules["xbmcgui"].Window, "getProperty", lambda self, _n: "", raising=False)
    found, text = home.check(sys.modules["xbmcaddon"].Addon())
    assert found == step, text


def test_external_version_is_learned_in_playback_and_home_uses_only_the_snapshot(
        kodi, service, monkeypatch, tmp_path):
    home = importlib.import_module("resources.lib.home")
    external = home.external_engine
    _completed_setup(tmp_path)
    url = "https://srv:8787"
    kodi.settings.update({"engine_mode": "external", "backend_url": url, "linked_key": "t"})
    addon = home.xbmcaddon.Addon()
    monkeypatch.setattr(type(addon), "getAddonInfo", lambda *_: "1.2.1")
    monkeypatch.setattr(home.urllib.request, "urlopen", lambda *_a, **_k: pytest.fail("unexpected network call"))
    tasks = []
    monkeypatch.setattr(service, "_thread", lambda work, name: tasks.append((work, name)))
    service.results.put(("session", service.playback_generation,
                         {"external_engine": {"version": 21, "distribution": "docker"}}, None, service._request_owner()))
    service.tick()

    assert home.check(addon) == (None, "External engine (your home server). Last connection succeeded.")
    assert home.version_summary(addon, external.snapshot(url)) == "Add-on 1.2.1 · External engine 21"
    assert len(tasks) == 1 and tasks[0][1] == "kodi-xray-external-updates"
    external.write_state(external._offers_file("docker"), {"checked": time.time(), "version": 22})
    assert home.version_summary(addon, external.snapshot(url)).endswith("\nExternal engine 22 available")

    class Item:
        def __init__(self, label, label2):
            self.label, self.label2 = label, label2

        def setArt(self, _art):
            pass

    def select(_dialog, heading, items, useDetails):
        assert heading == "Kodi X-Ray" and len(items) == 5 and useDetails
        assert items[-1].label2 == "Add-on 1.2.1 · External engine 21\nExternal engine 22 available"
        return -1

    monkeypatch.setattr(home.xbmcgui, "ListItem", Item, raising=False)
    monkeypatch.setattr(home.xbmcgui.Dialog, "select", select, raising=False)
    home.show()
    assert external.snapshot("http://other:8787") == {}
    assert external.snapshot(url + "/") == external.snapshot(url)

    service._record_external_engine(url, {}, None)  # An older engine answered normally.
    assert home.version_summary(addon, external.snapshot(url)).endswith("External engine version not reported")
    service._record_external_engine(url, None, service.api.ApiError("connection refused", refused=True))
    assert home.check(addon)[0] == "server"
    assert home.version_summary(addon, external.snapshot(url)).endswith("External engine unavailable")
    assert "unavailable" not in home.version_summary(addon, {})


def test_external_update_offer_requires_a_published_artifact_for_the_server(kodi):
    external = importlib.import_module("resources.lib.external_engine")

    def release(tag, *assets, **extra):
        return dict(extra, tag_name=tag, assets=[{"name": asset, "state": "uploaded"} for asset in assets])

    offers = [release("engine-v24", "xray-engine-windows-x86_64.tar.gz"),
              release("engine-v23", "docker-engine-v23.txt", prerelease=True),
              release("engine-v22", "docker-engine-v22.txt"),
              release("server-v13", "KodiXRayServerSetup.exe", "windows-engine-v23.txt"),
              release("server-v12", "KodiXRayServerSetup.exe", "KodiXRayServerSetup.exe.sha256", "windows-engine-v21.txt")]
    assert external._published_offer(offers, "docker") == 22
    assert external._published_offer(offers, "windows") == 21
    assert external._published_offer([offers[-2]], "windows") is None


def test_internal_version_summary_comes_from_the_selected_local_engine(kodi, monkeypatch, tmp_path):
    home = importlib.import_module("resources.lib.home")
    binary = tmp_path / "engine.exe"
    binary.touch()
    addon = home.xbmcaddon.Addon()
    monkeypatch.setattr(type(addon), "getAddonInfo", lambda *_: "1.2.1")
    monkeypatch.setattr(home, "default_engine_path", lambda: str(binary))
    monkeypatch.setattr(home, "internal_usable", lambda _path="": True)  # 1.4.3 (D-21): this device runs it
    engine = importlib.import_module("resources.lib.engine")
    monkeypatch.setattr(engine, "installed_version", lambda: "engine-v21")
    assert home.version_summary(addon, {"version": 20}) == "Add-on 1.2.1 · Internal engine 21"
    kodi.settings["engine_path"] = str(binary)
    assert home.version_summary(addon, {"version": 20}).endswith("Internal engine version not reported")


def test_diagnostics_settings_action_reads_only_saved_data(kodi, service, controller, monkeypatch):
    diagnostics = controller.diagnostics
    home = importlib.import_module("resources.lib.home")
    addon_dir = Path(home.__file__).parents[2]
    settings = ElementTree.parse(addon_dir / "resources/settings.xml")
    action = settings.find(".//group[@label='32162']/setting[@id='diagnostics']")
    assert action.findtext("data") == "RunScript(script.kodi.xray,diagnostics)"
    assert action.findtext("control/close") == "false"
    url = "http://srv:8787"
    token = "secret-access-token"
    kodi.settings.update({"engine_mode": "external", "backend_url": url, "linked_key": token})
    diagnostics.external_engine.remember(url, {"version": 22, "distribution": "docker"})
    calls = _cache_api(monkeypatch, controller, {"limit_mb": 150, "used_mb": 42, "free_mb": 9000, "max_mb": 9000})
    _sync(service)
    assert len(calls) == 1

    addon = home.xbmcaddon.Addon()
    monkeypatch.setattr(type(addon), "getAddonInfo", lambda *_: "1.2.1")
    monkeypatch.setattr(home.urllib.request, "urlopen", lambda *_a, **_k: pytest.fail("unexpected network call"))
    monkeypatch.setattr(home.xbmc, "getInfoLabel", lambda name: "22.0-RC2" if name == "System.BuildVersion" else "")
    rendered = []
    monkeypatch.setattr(home.xbmcgui.Dialog, "textviewer", lambda self, title, body: rendered.append((title, body)),
                        raising=False)
    diagnostics.show()
    assert "No analysis recorded yet." in rendered[-1][1]

    diagnostics.record_analysis(addon, "external", "screen", 124, 80, False)
    for panel, engine in zip((1000, 2000, 10000, 4000, 5000, 6000), (120, 200, 300, 800, 400, None)):
        diagnostics.record_analysis(addon, "external", "file", panel, engine, True)
    monkeypatch.setattr(sys, "argv", [str(addon_dir / "default.py"), "diagnostics"])
    runpy.run_path(str(addon_dir / "default.py"), run_name="__main__")
    title, text = rendered[-1]
    assert title == "Diagnostics"
    assert "Add-on 1.2.1 · External engine 22" in text and "Kodi 22.0-RC2" in text
    assert "Last connection succeeded" in text and "42 MB used · Limit 150 MB" in text
    assert "Picture source · Video file" in text and "Panel 6.00 s · Cache hit" in text
    assert "Median (n=5) · Engine 0.35 s (n=4) · Panel 5.00 s" in text
    assert token not in text and url not in text
    assert len(calls) == 1

    kodi.settings["backend_url"] = "http://different:8787"
    diagnostics.show()
    assert "No analysis recorded yet." in rendered[-1][1] and "42 MB" not in rendered[-1][1]


def test_displaying_a_result_records_analysis_but_reopening_it_does_not(service, kodi, controller, monkeypatch):
    timings = []
    monkeypatch.setattr(controller.diagnostics, "record_analysis", lambda *_args: timings.append(_args[1:]))
    service._analysis_requested = (service.generation, time.monotonic() - 1)
    service._open_analysing("/api/v1/xray/frame")
    result = {"people": [], "crew": [], "latency_ms": 321, "cache_hit": False}
    service._show(result)
    service._show(result)
    assert len(timings) == 1
    mode, source, panel_ms, engine_ms, cached = timings[0]
    assert (mode, source, engine_ms, cached) == ("internal", "screen", 321, False)
    assert panel_ms >= 1000


def test_the_paused_frame_is_let_go_when_playback_goes_on(service):
    """Review #22: the last screenshot stayed in memory after resume and stop."""
    service.last_payload = {"media": {"unique_ids": {"tmdb": "1"}}, "image": "x" * 1000}
    service.resume()
    assert service.last_payload == {"media": {"unique_ids": {"tmdb": "1"}}}
    assert service._current_titles() == ["movie:1"]
    service.last_payload = {"media": {}, "image": "x"}
    service.stop()
    assert "image" not in service.last_payload


# -- owner, 2026-12-13: X-Ray's own panel was in the picture ---------------------------------
# On CB1 (LibreELEC, Kodi 22, Dolby Vision) RenderCapture returns the picture with Kodi's GUI on
# it. Since 1.0.7 the dock opened before the capture, so its crew photos were found as faces at
# the same two places every time, one shown as a "Possible" cast member (Paul Rudd) with no frame
# on screen, and the Faces style refused the frame.

def test_the_picture_is_taken_before_the_dock_opens(service, kodi, controller, panels, monkeypatch):
    c = service
    docks_at_capture = []

    def capture():
        docks_at_capture.append(len(panels))
        return b"\0" * 16, 2, 2

    _session(c, crew=CREW, gallery_queued=0)
    _press(c, kodi, controller, monkeypatch, capture=capture)
    assert docks_at_capture == [0]
    assert len(panels) == 1 and c.overlay is panels[0] and panels[0].result["crew"] == CREW


def test_an_open_dock_is_hidden_while_the_picture_is_taken(service, kodi, controller, panels, monkeypatch):
    """A press that waited for the engine: the dock is already open when the picture is taken."""
    c = service
    _press(c, kodi, controller, monkeypatch)
    dock, seen = panels[0], []
    dock.hide_for_capture = lambda: (seen.append("hide"), True)[1]
    dock.show_after_capture = lambda: seen.append("show")
    monkeypatch.setattr(controller, "capture_video", lambda: (seen.append("capture"), (b"\0" * 16, 2, 2))[1])
    c._capture_and_send()
    assert seen == ["hide", "capture", "show"] and c.overlay is dock and len(panels) == 1


@pytest.mark.parametrize("on_screen", [None, "Window.IsActive(videoosd)", "panel"])
def test_capture_waits_for_the_closing_osd_or_panel_then_one_frame(service, kodi, controller, panels, monkeypatch,
                                                                    on_screen):
    """rc131: a dock or OSD closing at the press could be in a CB1 picture (RenderCapture has the GUI)."""
    waits, seen = [], []
    tick = controller.Controller.CAPTURE_TICK

    def gone():
        kodi.true.discard("Window.IsActive(videoosd)")
        controller.HOME.clearProperty(controller.PANEL_PROPERTY)

    def wait(seconds=0):
        waits.append(seconds)
        if len(waits) == 3:
            gone()
        return False

    if on_screen == "panel":
        controller.HOME.setProperty(controller.PANEL_PROPERTY, "closing")
    elif on_screen:
        kodi.true.add(on_screen)
    monkeypatch.setattr(controller.MONITOR, "waitForAbort", wait)
    _press(service, kodi, controller, monkeypatch, capture=lambda: (seen.append(list(waits)), (b"\0" * 16, 2, 2))[1])
    # Nothing on screen: no wait at all. Otherwise polls until it is gone, then one more frame.
    assert seen == [[] if on_screen is None else [tick] * 4]


def test_capture_settle_wait_is_bounded(service, kodi, controller, panels, monkeypatch):
    waits, seen = [], []
    kodi.true.add("Window.IsActive(videoosd)")  # never closes
    monkeypatch.setattr(controller.MONITOR, "waitForAbort", lambda seconds=0: waits.append(seconds) and False)
    _press(service, kodi, controller, monkeypatch, capture=lambda: (seen.append(len(waits)), (b"\0" * 16, 2, 2))[1])
    c = controller.Controller
    assert seen == [round(c.CAPTURE_SETTLE_MAX / c.CAPTURE_TICK) + 1] and sum(waits) <= c.CAPTURE_SETTLE_MAX + 0.1


def test_a_paused_seekbar_never_holds_the_capture(service, kodi, controller, panels, monkeypatch):
    """CB1 phase 4: Kodi keeps the seekbar up while paused; waiting for it cost the 1 s cap per press."""
    waits, seen = [], []
    kodi.true.add("Window.IsActive(seekbar)")
    monkeypatch.setattr(controller.MONITOR, "waitForAbort", lambda seconds=0: waits.append(seconds) and False)
    _press(service, kodi, controller, monkeypatch, capture=lambda: (seen.append(len(waits)), (b"\0" * 16, 2, 2))[1])
    assert seen[0] <= 2  # closed, one frame; never the 1 s cap


def test_surface_capture_never_waits_for_the_gui(service, kodi, controller, panels, monkeypatch):
    """Sony phase 4: PixelCopy has no GUI, and Estuary keeps its paused seekbar up (1.4 s per press)."""
    waits, seen = [], []
    kodi.true.add("Window.IsActive(seekbar)")  # never closes
    monkeypatch.setattr(controller.surface, "active", lambda: True)
    monkeypatch.setattr(controller.surface, "capture", lambda: (seen.append(len(waits)), (b"\0" * 16, 2, 2))[1])
    monkeypatch.setattr(controller.MONITOR, "waitForAbort", lambda seconds=0: waits.append(seconds) and False)
    _press(service, kodi, controller, monkeypatch)
    assert seen == [0]


@pytest.mark.parametrize("busy", ["Player.Caching", "Player.Seeking"])
@pytest.mark.parametrize("polls", [3, None])
def test_capture_waits_while_kodi_caches_or_seeks_bounded(service, kodi, controller, panels, monkeypatch, busy, polls):
    """CB1 phase 4: RenderCapture while Kodi caches returns only the GUI on a blank plane."""
    waits, seen = [], []
    c = controller.Controller

    def wait(seconds=0):
        waits.append(seconds)
        if len(waits) == polls:
            kodi.true.discard(busy)
        return False

    kodi.true.add(busy)
    monkeypatch.setattr(controller.MONITOR, "waitForAbort", wait)
    _press(service, kodi, controller, monkeypatch, capture=lambda: (seen.append(len(waits)), (b"\0" * 16, 2, 2))[1])
    cap = round(c.CAPTURE_PLAYER_MAX / c.CAPTURE_TICK)
    assert seen == [(polls or cap) + 1]  # the polls, then one frame; never past the cap
    assert sum(waits) <= c.CAPTURE_PLAYER_MAX + c.CAPTURE_TICK + 1e-9
    assert service._capture_wait["player"] == (polls or cap) and service._capture_wait["gui"] == 0


def test_a_seek_that_ends_during_the_press_asks_again_at_the_new_picture(service, kodi, controller, panels, monkeypatch):
    """20 Dec 2026, CB1 (a film on an HDD, a web stream): Kodi tells about a seek when it is done. A press
    made before that was cancelled by it, and nothing came on screen."""
    captured, sent, waits = [], [], []
    kodi.true.add("Player.Caching")

    def wait(seconds=0):
        waits.append(seconds)
        if len(waits) == 2:
            service.seek()  # Kodi calls add-ons back inside a wait
            kodi.true.discard("Player.Caching")
        return False

    monkeypatch.setattr(controller.MONITOR, "waitForAbort", wait)
    _press(service, kodi, controller, monkeypatch, capture=lambda: captured.append(True) or (b"\0" * 16, 2, 2),
           spawn=lambda *a: sent.append(a[0]))
    assert captured == [] and sent == [] and service._press_again  # the picture was still the old one
    service.tick()
    assert captured == [True] and sent.count("xray") == 1 and not service._press_again
    service.tick()
    assert captured == [True]  # once


@pytest.mark.parametrize("source", ["screen", "file"])
def test_a_seek_after_the_request_left_replaces_that_answer(service, kodi, controller, panels, monkeypatch, source):
    kodi.settings["frame_source"] = source
    presses = []
    _press(service, kodi, controller, monkeypatch)
    old, trigger = service.generation, service.manual_trigger
    monkeypatch.setattr(service, "manual_trigger", lambda: presses.append(1) or trigger())
    service.seek()
    assert service.overlay is None
    service.tick()
    assert presses == [1] and service.generation > old and service.overlay is not None


@pytest.mark.parametrize("ended", ["answer", "problem", "resume", "stop", "none"])
def test_a_seek_without_a_waiting_press_only_closes_the_panel(service, kodi, controller, panels, monkeypatch, ended):
    if ended == "none":
        kodi.true |= {"VideoPlayer.IsFullscreen", "Player.Paused"}
    else:
        _press(service, kodi, controller, monkeypatch)
    if ended == "answer":
        feed(service, ("xray", service.generation, {"people": [], "media_key": "k"}, None))
        assert service._finished_generation == service.generation
    elif ended == "problem":
        service._problem("Couldn\u2019t capture the frame")
    elif ended in ("resume", "stop"):
        getattr(service, ended)()
    monkeypatch.setattr(service, "manual_trigger", lambda: pytest.fail("pressed by itself"))
    service.seek()
    assert not service._press_again
    service.tick()


def test_after_a_seek_the_closing_seek_bar_gets_longer_once(service, kodi, controller, panels, monkeypatch):
    """21 Dec 2026, CB1: right after the seek bar closed, the capture was the picture from before the seek."""
    waits, bar = [], "Window.IsActive(seekbar)"
    monkeypatch.setattr(controller.MONITOR, "waitForAbort", lambda s=0: waits.append(round(s, 2)))
    monkeypatch.setattr(service, "_gui_on_picture", lambda: False)
    kodi.true |= {"VideoPlayer.IsFullscreen", "Player.Paused"}

    def last_wait():
        waits.clear()
        kodi.true.add(bar)
        _press(service, kodi, controller, monkeypatch)
        service.close_overlay()
        return waits[-1]

    assert last_wait() == service.CAPTURE_TICK
    service.seek()
    assert last_wait() == service.CAPTURE_SEEK_WAIT
    assert last_wait() == service.CAPTURE_TICK  # once
    service.seek()
    kodi.true.discard(bar)  # it went by itself: nothing to wait for
    waits.clear()
    _press(service, kodi, controller, monkeypatch)
    assert waits == []


def test_two_seeks_before_the_next_step_still_ask_once(service, kodi, controller, panels, monkeypatch):
    presses = []
    _press(service, kodi, controller, monkeypatch)
    monkeypatch.setattr(service, "manual_trigger", lambda: presses.append(1))
    service.seek()
    service.seek()
    service.tick()
    service.tick()
    assert presses == [1]


def test_a_problem_that_closed_by_itself_is_not_asked_again_by_a_seek(service, kodi, controller, panels, monkeypatch):
    _press(service, kodi, controller, monkeypatch)
    service._problem("Couldn\u2019t capture the frame")
    service._analysing = None  # its time is over
    service.close_overlay()
    service.seek()
    assert not service._press_again


def test_a_press_given_up_waiting_for_the_pause_is_not_asked_again(service, kodi, controller, panels, monkeypatch):
    _press(service, kodi, controller, monkeypatch)
    service._pause_wait = (service.generation, 0)
    assert service._pause_ready() is False
    service._analysing = None
    service.seek()
    assert not service._press_again


def test_playing_on_after_a_seek_ends_its_longer_wait(service, kodi, controller, panels, monkeypatch):
    service.seek()
    assert service._seeked
    service.resume()
    assert not service._seeked


def test_playing_on_after_the_seek_forgets_the_press(service, kodi, controller, panels, monkeypatch):
    _press(service, kodi, controller, monkeypatch)
    service.seek()
    service.resume()
    monkeypatch.setattr(service, "manual_trigger", lambda: pytest.fail("pressed by itself"))
    service.tick()


@pytest.mark.parametrize("cancel", ["generation", "abort"])
def test_resume_or_shutdown_during_the_capture_wait_ends_it_without_a_capture(service, kodi, controller, panels,
                                                                             monkeypatch, cancel):
    """Neon gate #1: Play, Stop, Seek or Kodi's shutdown during the wait ends it at once (no last
    frame wait), takes no picture and is neither learned by Automatic nor logged as a failure."""
    waits, captured, fallback = [], [], []
    kodi.settings.update(frame_source="auto", debug_logging="true")
    kodi.true.add("Player.Caching")  # never ends

    def wait(seconds=0):
        waits.append(seconds)
        if len(waits) == 2:
            if cancel == "generation":
                service.generation += 1  # what resume(), stop() and seek() do
            else:
                kodi.aborting = True
        return kodi.aborting

    monkeypatch.setattr(controller.MONITOR, "waitForAbort", wait)
    monkeypatch.setattr(controller.Preference, "capture_failed", lambda *_: pytest.fail("learned"))
    monkeypatch.setattr(service, "_automatic_file", lambda *a: fallback.append(a))
    _press(service, kodi, controller, monkeypatch, capture=lambda: captured.append(True) or (b"\0" * 16, 2, 2))
    assert captured == [] and fallback == [] and len(waits) == 2
    assert "automatic" not in (service._attempt or {})
    assert service._capture_cancelled(service.generation) == (cancel == "abort")


def test_pause_by_auto_pause_starts_an_attempt_and_settles_what_it_closed(service, kodi, controller, panels,
                                                                         monkeypatch):
    """Neon gate #6: auto_pause is a press too: its attempt line and the wait for the closed dock."""
    kodi.settings.update(auto_pause="true", debug_logging="true", pause_debounce_ms="0")
    _press(service, kodi, controller, monkeypatch)
    assert service.overlay is not None
    monkeypatch.setattr(service, "settings", lambda: pytest.fail("settings read for the attempt"))
    service.pause()
    assert service.overlay is None and service._capture_settle == service.generation
    assert service._attempt["generation"] == service.generation and service._attempt["source"] == "screen"
    service.pause()  # nothing open now
    assert service._capture_settle is None and service._attempt["generation"] == service.generation


def _attempt_request(service, kodi, controller, monkeypatch, image, logs):
    monkeypatch.setattr(controller.xbmc, "log", lambda message, *_: logs.append(message))
    _press(service, kodi, controller, monkeypatch, capture=lambda: (image, 64, 64))
    service.engine_live = True
    answer = {"people": [{"accepted": True}, {"accepted": False}], "unknown_faces": 2, "cache_hit": False}

    class Api:
        def __init__(self, *_):
            pass

        def post(self, _path, _payload):
            return dict(answer)

    monkeypatch.setattr(controller, "XRayApi", Api)
    monkeypatch.setattr(service, "_add_portraits", lambda *_: None)
    monkeypatch.setattr(service, "_thread", lambda target, name: target() if name == "kodi-xray-xray" else None)
    controller.Controller._spawn(service, "xray", service.generation, service.last_endpoint, service.last_payload)
    return [message for message in logs if message.startswith("Kodi X-Ray: attempt ")]


def test_attempt_line_costs_nothing_without_debug_logging(service, kodi, controller, panels, monkeypatch):
    monkeypatch.setattr(controller, "frame_digest", lambda *_: pytest.fail("hashed without debug logging"))
    assert _attempt_request(service, kodi, controller, monkeypatch, b"\0" * 64 * 64 * 4, []) == []
    assert service._attempt is None


def test_attempt_line_once_per_request_with_debug_logging(service, kodi, controller, panels, monkeypatch):
    import hashlib

    kodi.settings["debug_logging"] = "true"
    image = bytes(range(256)) * 64  # 64 x 64 BGRA
    lines = _attempt_request(service, kodi, controller, monkeypatch, image, [])
    assert len(lines) == 1
    record = json.loads(lines[0][len("Kodi X-Ray: attempt "):])
    pixels = [image[i:i + 4] for i in range(0, len(image), 4)]
    luma = sum(299 * p[2] + 587 * p[1] + 114 * p[0] for p in pixels) / (1000.0 * len(pixels))
    assert record["id"] == service._progress["id"] and len(record["id"]) == 16  # keyed by the progress id
    assert record["sha256"] == hashlib.sha256(image).hexdigest()[:12] and record["luma"] == round(luma, 1)
    assert (record["engine"], record["source"], record["path"], record["color"]) == (
        "internal", "screen", "render_capture", "sdr")
    assert record["time_ms"] == {"press": 1000, "capture": 1000, "send": 1000}
    assert (record["width"], record["height"], record["aspect"]) == (64, 64, 1.0)
    assert record["seeking"] is False and record["caching"] is False and "version" in record
    assert record["wait"]["player"] == record["wait"]["gui"] == 0 and "ms" in record["wait"]
    assert (record["accepted"], record["possible"], record["unknown"], record["cache_hit"]) == (1, 1, 2, False)


def test_a_failed_capture_still_says_so_in_the_dock(service, kodi, controller, panels, monkeypatch):
    def no_picture():
        raise controller.CaptureError("video frame capture failed")

    monkeypatch.setattr(controller, "android_surface_video", lambda: False)
    _press(service, kodi, controller, monkeypatch, capture=no_picture)
    assert panels[0].result["analysing"]["error"] == "Couldn\u2019t capture the frame"


def test_saved_answers_are_cleared_once_after_the_update(kodi, monkeypatch, tmp_path):
    """1.0.7.4: answers saved by 1.0.7 to 1.0.7.3 can hold the dock's crew photos as faces; they
    go once (cast photos and face data stay), never again after."""
    import sqlite3

    maintenance = importlib.import_module("resources.lib.maintenance")
    monkeypatch.setattr(maintenance, "_base", lambda: str(tmp_path))
    (tmp_path / "engine-data").mkdir()
    database = tmp_path / "engine-data" / "xray.db"
    with sqlite3.connect(database) as connection:
        connection.executescript(
            "CREATE TABLE analyses (id INTEGER PRIMARY KEY, response_json TEXT);"
            "CREATE TABLE detections (id INTEGER PRIMARY KEY,"
            " analysis_id INTEGER NOT NULL REFERENCES analyses(id) ON DELETE CASCADE);"
            "CREATE TABLE embeddings (id INTEGER PRIMARY KEY);"
            "INSERT INTO analyses(id, response_json) VALUES (1, 'paul rudd'), (2, 'x');"
            "INSERT INTO detections(analysis_id) VALUES (1), (2); INSERT INTO embeddings DEFAULT VALUES;")
    assert maintenance.drop_saved_analyses_once() == 2
    with sqlite3.connect(database) as connection:
        assert [connection.execute("SELECT COUNT(*) FROM " + t).fetchone()[0]
                for t in ("analyses", "detections", "embeddings")] == [0, 0, 1]
        connection.execute("INSERT INTO analyses(id, response_json) VALUES (3, 'new and right')")
    assert maintenance.drop_saved_analyses_once() is None  # once only
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM analyses").fetchone()[0] == 1


def test_no_engine_data_yet_is_marked_done(kodi, monkeypatch, tmp_path):
    maintenance = importlib.import_module("resources.lib.maintenance")
    monkeypatch.setattr(maintenance, "_base", lambda: str(tmp_path))
    assert maintenance.drop_saved_analyses_once() == 0
    assert maintenance.drop_saved_analyses_once() is None


# -- 1.2.0: the internal engine only while it is needed ------------------------------------------

@pytest.fixture
def lifecycle(service, controller, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(service, "engine_mode", lambda: "internal")
    playing = [None]
    monkeypatch.setattr(controller, "active_video_player_id", lambda: playing[0])
    starts, stops, sessions = [], [], []
    monkeypatch.setattr(service, "start_engine", lambda force=False, quiet=False: starts.append(force) or True)
    monkeypatch.setattr(controller.ENGINE, "idle_stop", lambda: stops.append(1), raising=False)
    monkeypatch.setattr(controller.ENGINE, "running", lambda: True, raising=False)
    monkeypatch.setattr(service, "session_start", lambda: sessions.append(1))
    monkeypatch.setattr(service, "_note_engine_models", lambda: None)
    monkeypatch.setattr(service, "detect_source", lambda: "local")
    monkeypatch.setattr(service, "_warm_video_file", lambda: None)
    return clock, playing, starts, stops, sessions


def test_an_engine_that_nothing_uses_stops_after_90_seconds(service, controller, lifecycle):
    clock, playing, starts, stops, _sessions = lifecycle
    service.engine_live = True
    service._engine_ready(True)  # Kodi started it: models checked, nothing plays
    clock[0] += 89
    service._engine_idle_tick()
    assert stops == []
    clock[0] += 2
    service._engine_idle_tick()
    assert stops == [1] and not service.engine_live and service.engine_signature is None
    assert controller.HOME.getProperty("XRay.EngineIdle") == "true"


def test_a_playback_starts_a_stopped_engine_and_its_session_waits_for_it(service, controller, lifecycle):
    clock, playing, starts, stops, sessions = lifecycle
    service.engine_live = service.engine_starting = False
    playing[0] = 1
    service.playback_started()
    assert starts == [True] and sessions == []  # once, by _engine_ready (never twice)
    service.engine_starting, service.engine_live = False, True
    service._engine_ready(True)
    assert sessions == [1] and service.engine_idle_at is None
    assert controller.HOME.getProperty("XRay.EngineIdle") == ""


def test_a_running_engine_is_kept_through_playback_and_stops_90_s_after_it(service, controller, lifecycle):
    clock, playing, starts, stops, sessions = lifecycle
    service.engine_live = True
    playing[0] = 1
    service.playback_started()
    assert starts == [] and sessions == [1]
    clock[0] += 3600
    service._engine_idle_tick()
    assert stops == []  # a two-hour movie: never stopped while it plays
    playing[0] = None
    service.stop()
    clock[0] += 60
    service._engine_idle_tick()
    assert stops == []
    playing[0] = 1
    service.playback_started()  # the next episode within 90 s: the same engine
    clock[0] += 120
    service._engine_idle_tick()
    assert stops == [] and starts == []


def test_an_open_panel_or_a_download_keeps_the_engine(service, controller, lifecycle):
    clock, playing, starts, stops, _sessions = lifecycle
    service.engine_live = True
    service.engine_idle_at = clock[0]
    controller.HOME.setProperty("XRay.Downloading", "true")
    service._engine_idle_tick()
    assert stops == []
    controller.HOME.clearProperty("XRay.Downloading")
    clock[0] += 31
    service._engine_idle_tick()
    assert stops == [1]


def test_the_start_page_says_ready_while_the_engine_waits_for_a_playback(kodi, monkeypatch, tmp_path):
    home = importlib.import_module("resources.lib.home")
    engine_file = tmp_path / "xray-engine"
    engine_file.write_text("x")
    kodi.settings.update({"engine_mode": "internal", "tmdb_token": "k"})
    monkeypatch.setattr(home, "internal_supported", lambda: True)
    monkeypatch.setattr(home, "default_engine_path", lambda: str(engine_file))
    monkeypatch.setattr(home, "_health", lambda url: None)
    window = home.xbmcgui.Window(10000)
    monkeypatch.setattr(home.xbmcgui, "Window", lambda *_a: window)  # one Home window, as in Kodi
    window.setProperty("XRay.EngineIdle", "true")
    window.setProperty("XRay.EngineModels", "ok")
    try:
        step, text = home.check(home.xbmcaddon.Addon())
        assert step is None and "starts when you play" in text
        window.setProperty("XRay.EngineModels", "missing")
        step, _text = home.check(home.xbmcaddon.Addon())
        assert step == "engine"
    finally:
        window.clearProperty("XRay.EngineIdle")
        window.clearProperty("XRay.EngineModels")


@pytest.mark.parametrize("previous, healthy", [("ok", True), ("missing", True),
                                               ("missing", False), ("", True), ("missing", None)])
def test_replacement_of_an_idle_engine_rechecks_unhealthy_or_unknown_models(
        service, kodi, controller, monkeypatch, tmp_path, previous, healthy):
    home = importlib.import_module("resources.lib.home")
    binary = tmp_path / "engine"
    binary.touch()
    kodi.settings["tmdb_token"] = "key"
    monkeypatch.setattr(home, "internal_supported", lambda: True)
    monkeypatch.setattr(home, "default_engine_path", lambda: str(binary))
    monkeypatch.setattr(home.xbmcgui, "Window", lambda *_: service.home)
    probes = []
    monkeypatch.setattr(home, "_health", lambda url: probes.append(url) or healthy)
    monkeypatch.setattr(service, "_thread", lambda run, name: run() if name == "kodi-xray-models" else None)
    monkeypatch.setattr(service.engine, "idle_stop", lambda: None, raising=False)
    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])

    service.home.setProperty("XRay.EngineIdle", "true")
    service.home.setProperty("XRay.EngineModels", previous)
    if previous == "ok":
        service._engine_update_tick()
        service._engine_update["ready"] = "engine-new"
        service.tick()  # automatic update requests the restart once idle
    else:
        service.home.setProperty("XRay.RestartEngine", "true")  # repair from Finish Setup
    service.tick()
    if previous == "ok":
        assert service.engine.starts == 0 and probes == []
        assert home.check(service.addon)[0] is None
        assert not service._engine_for_playback() and service.engine.starts == 1
    else:
        assert service.engine.starts == 1 and service.engine_starting
    assert not service.home.getProperty("XRay.EngineIdle")
    assert not service.home.getProperty("XRay.RestartEngine")
    feed(service, ready(service))
    assert probes == [service.engine.url] * (2 if healthy is None else 1)
    if healthy is None:
        feed(service, ("engine_models", service.engine.serial - 1, True, None))
    expected = "" if healthy is None else ("ok" if healthy else "missing")
    assert service.home.getProperty("XRay.EngineModels") == expected

    clock[0] = service.engine_idle_at
    service.tick()
    assert service.home.getProperty("XRay.EngineIdle") == "true"
    assert home.check(service.addon)[0] == ("starting" if healthy is None else (None if healthy else "engine"))
    assert len(probes) == (2 if healthy is None else 1)  # Home never probes a stopped engine
    assert not service.home.getProperty("XRay.RestartEngine")
    home._menu_status(False)
    assert (service.home.getProperty("XRay.RestartEngine") == "true") == (healthy is None)


def test_an_engine_is_never_started_on_a_port_another_program_holds(kodi, monkeypatch, tmp_path):
    engine = importlib.import_module("resources.lib.engine")
    path = tmp_path / "xray-engine"
    path.write_text("x")
    monkeypatch.setattr(engine, "internal_supported", lambda: True)
    monkeypatch.setattr(engine, "kill_stale_engines", lambda *_a: None)
    monkeypatch.setattr(engine, "wait_port_free", lambda port, seconds: False)
    popen = []
    monkeypatch.setattr(engine.subprocess, "Popen", lambda *a, **k: popen.append(a))
    error = engine.Engine().start(str(path), 8789, "key")
    assert popen == [] and "port 8789 is used by another program" in error


def test_the_dock_never_stays_open_when_kodi_cannot_say_what_plays(service, kodi, controller, panels, monkeypatch):
    monkeypatch.setattr(controller, "current_media", lambda include_file=True: None)
    monkeypatch.setattr(service, "_live_tv", lambda: False)
    monkeypatch.setattr(controller, "engine_version_number", lambda *_: 20)
    kodi.settings.update(engine_mode="external", frame_source="file")
    service._open_analysing("/api/v1/xray/video")
    service._request_from_file()
    assert panels and panels[-1].result["analysing"].get("error")


def test_a_playing_video_keeps_a_server_awake_and_its_open_video_open(service, controller, kodi, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    playing = [1]
    monkeypatch.setattr(controller, "active_video_player_id", lambda: playing[0])
    monkeypatch.setattr(controller, "playback_position", lambda: 120.0)
    monkeypatch.setattr(service, "_thread", lambda target, name: target())
    sent = []

    class Api:
        def __init__(self, url, token, timeout):
            self.url = url

        def get(self, path):
            sent.append(("GET", self.url, path))

        def post(self, path, payload):
            sent.append(("POST", self.url, path, payload))

    monkeypatch.setattr(controller, "XRayApi", Api)
    monkeypatch.setattr(service, "engine_mode", lambda: "external")
    kodi.settings.update(backend_url="http://server:8787", linked_key="x" * 24)
    service._keep_alive_tick()
    assert sent == [("GET", "http://server:8787", "/api/v1/ping")]
    service._keep_alive_tick()
    assert len(sent) == 1  # every 45 s, not every tick
    clock[0] += 46
    service.open_video = (service.playback_generation, "http://kodi:1/v", "http://server:8787", "t")
    service._keep_alive_tick()
    assert sent[-1] == ("POST", "http://server:8787", "/api/v1/video/open",
                        {"video_url": "http://kodi:1/v", "position": 120.0})
    clock[0] += 46
    playing[0] = None
    service._keep_alive_tick()
    assert len(sent) == 2  # nothing plays: the server may sleep


def test_cold_press_waits_for_readiness_before_sending(service, controller, monkeypatch):
    c = service
    c.start_engine()
    sent = []
    monkeypatch.setattr(c, "_thread", lambda f, name: sent.append(name))
    c._spawn("xray", c.generation, "/api/v1/xray/video", {})
    assert not sent and c.retry_pending
    c._engine_ready(True)
    assert c.requests == 1 and not c.retry_pending


def test_failed_start_does_not_send_any_analysis(service, controller, monkeypatch):
    c = service
    c.engine.error = "port 8789 is used by another program"
    assert not c.start_engine()
    sent = []
    monkeypatch.setattr(c, "_thread", lambda f, name: sent.append(name))
    c._spawn("xray", c.generation, "/api/v1/xray/video", {})
    assert not sent and "port" in c.told[-1]


def test_next_episode_invalidates_the_previous_press(service, controller, monkeypatch):
    c = service
    old = c.generation
    shown, dropped = [], []
    monkeypatch.setattr(c, "_show", shown.append)
    monkeypatch.setattr(c, "_engine_for_playback", lambda: False)
    monkeypatch.setattr(controller.FILES, "unshare", lambda: dropped.append(True))
    c.last_payload = {"media": {"title": "Old"}}
    c.due_at = 0
    c.retry_pending = True
    c.playback_started()
    feed(c, ("xray", old, {"media_key": "old"}, None))
    assert dropped and not shown and not c.last_payload
    assert not c.retry_pending and c.due_at is None and not c.requests


def test_replaced_engine_answer_is_discarded(service, controller, monkeypatch):
    c = service
    c.engine_live = True
    shown = []
    monkeypatch.setattr(c, "_show", shown.append)
    monkeypatch.setattr(c, "_thread", lambda f, name: f())
    monkeypatch.setattr(controller, "XRayApi", lambda *a: type("Api", (), {
        "post": lambda *_: {"media_key": "old"}})())
    c._spawn("xray", c.generation, "/api/v1/xray/frame", {})
    c.engine.serial += 1
    c.engine_live = False
    c.tick()
    assert not shown


def test_style_change_does_not_wake_an_idle_engine(service, controller, kodi, monkeypatch):
    c = service
    c.start_engine()
    monkeypatch.setattr(c.engine, "idle_stop", lambda: None, raising=False)
    c._engine_ready(True)
    c.engine_idle_at = 0
    c._engine_idle_tick()
    kodi.settings["panel_style"] = "faces"
    controller.XRayMonitor(c).onSettingsChanged()
    assert c.engine.starts == 1 and not c.engine_live


def test_no_idle_server_wake_for_cache(service, controller, kodi, monkeypatch):
    kodi.settings.update(engine_mode="external", backend_url="http://srv", linked_key="dummy")
    calls = _cache_api(monkeypatch, controller, {"limit_mb": 100, "max_mb": 200})
    service._cache_sync_tick()
    assert not calls and service._cache_sync["thread"] is None


def test_startup_that_answers_late_has_an_idle_deadline(service):
    c = service
    c.start_engine()
    feed(c, ready(c, False), ("ping", c.engine.serial, "ok", None))
    assert c.engine_idle_at is not None and c._can_send()


def test_server_cache_normalizes_url_before_first_pull(service, kodi, controller, monkeypatch):
    kodi.settings.update(engine_mode="external", backend_url="http://srv:8787/", linked_key="test")
    calls = _cache_api(monkeypatch, controller, {"limit_mb": 75, "max_mb": 200})
    _sync(service)
    kodi.settings["backend_url"] = "http://srv:8787"
    service._cache_sync_tick()
    assert calls == [("GET", "/api/v1/cache", None)]
    assert kodi.settings["cache_server_mb"] == "75"


@pytest.mark.parametrize("changed", [dict(backend_url="http://new"), dict(engine_mode="internal"),
                                     dict(linked_key="new")])
def test_cache_response_belongs_to_the_engine_that_was_asked(service, kodi, controller, monkeypatch, changed):
    kodi.settings.update(engine_mode="external", backend_url="http://srv", linked_key="test", cache_server_mb="100")

    class Api:
        def get(self, path):
            kodi.settings.update(changed)
            return {"limit_mb": 150}

    monkeypatch.setattr(controller, "XRayApi", lambda *a: Api())
    _sync(service)
    assert kodi.settings["cache_server_mb"] == "100"
    assert service._cache_sync["done"] is None


def test_automatic_update_never_installs_an_older_engine(download):
    version = download["live"].parent / "version.txt"
    version.write_text("engine-v20")
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"older")])
    assert download["engine"].download_engine()[0] == "current"
    assert version.read_text() == "engine-v20"
    assert (download["live"] / "xray-engine").read_text() == "old"


@pytest.mark.parametrize("binary", ["xray-engine", "xray-engine.exe"])
def test_broken_engine_package_preserves_live_build(download, monkeypatch, binary):
    engine = download["engine"]
    monkeypatch.setattr(engine, "default_engine_path", lambda: str(download["live"] / binary))
    ended = []
    monkeypatch.setattr(engine, "_release_live_engine", lambda: ended.append(True))
    download["archive"] = make_tar([file_member("xray-engine/readme")])
    assert engine.download_engine(force=True)[0] == "error"
    assert not ended and (download["live"] / "xray-engine").read_text() == "old"


def test_switching_source_closes_old_server_video(service, controller, monkeypatch, kodi):
    kodi.settings.update(engine_mode="external", frame_source="file", backend_url="http://old", linked_key="test")
    service._source_settings = service._source_signature()
    service.open_video = (service.playback_generation, "url", "http://old", "test")
    service._playing = True
    closed = []
    monkeypatch.setattr(service, "_thread", lambda f, name: f())
    monkeypatch.setattr(service, "_send_close", lambda url, server, token: closed.append(server))
    monkeypatch.setattr(service, "session_start", lambda: None)
    kodi.settings.update(frame_source="screen", backend_url="http://new")
    service.settings_changed()
    assert closed == ["http://old"] and service.open_video is None


def test_frame_upload_matches_json_and_reuses_the_exact_capture(
        service, kodi, controller, panels, monkeypatch):
    import base64
    pixels = bytearray(bytes(range(256)) * 4)
    original = bytes(pixels)
    _press(service, kodi, controller, monkeypatch, capture=lambda: (pixels, 16, 16))
    payload = service.last_payload
    payload["media"]["title"] = '雪 "image": "quoted" \\ \n 🎬'
    pixels[:] = bytes(len(pixels))
    calls = []
    api = controller.XRayApi("http://example.invalid", "test")

    def request(method, path, body, headers):
        calls.append(json.loads(body))
        return 200, "application/json", b"{}"

    monkeypatch.setattr(api, "_request", request)
    for attempt in ("first", "second"):
        api.post(service.last_endpoint, dict(payload, progress_id=attempt))
        assert calls[-1] == dict(payload, progress_id=attempt, image=base64.b64encode(original).decode("ascii"))
    assert "progress_id" not in payload
    assert base64.b64decode(calls[-1]["image"], validate=True) == original


@pytest.mark.parametrize("value", ["arbitrary \"string\"\n", "test", "", None])
def test_ordinary_api_images_still_use_the_json_encoder(controller, monkeypatch, value):
    api = controller.XRayApi("http://example.invalid", "test")
    bodies = []
    monkeypatch.setattr(api, "_request", lambda method, path, body, headers:
                        (bodies.append(body) or (200, "application/json", b"{}")))
    api.post("/api/v1/xray/frame", {"image": value})
    assert json.loads(bodies[-1]) == {"image": value}


def test_screen_capture_without_playback_time_bypasses_cache(service, kodi, controller, panels, monkeypatch):
    _press(service, kodi, controller, monkeypatch)
    monkeypatch.setattr(controller, "playback_position", lambda: None)
    service._capture_and_send()
    assert service.last_payload["use_cache"] is False


def test_ping_restart_reuses_clean_capture_and_refreshes_video_token(service, kodi, controller, panels, monkeypatch):
    c = service
    c.start_engine()
    c._engine_ready(True)
    _press(c, kodi, controller, monkeypatch)
    captured = c.last_payload
    c.open_video = (c.playback_generation, "url", c.engine.url, c.engine.token)
    cool_down_over(c)
    feed(c, ("ping", c.engine.serial, "down", None))
    assert c.retry_pending and c.engine_starting
    sent = []
    c._spawn = lambda kind, generation, path, payload: sent.append((kind, payload))
    c.engine.token = "replacement"
    feed(c, ready(c))
    assert [kind for kind, _ in sent] == ["session", "xray"] and not c.requests
    assert sent[1][1] is captured
    assert c.open_video[-1] == "replacement" and not c.retry_pending


@pytest.mark.parametrize("finish", ["photos", "ready", "timeout", "error", "show", "cancel", "before"])
def test_first_unknown_while_credits_are_pending(service, kodi, controller, panels, monkeypatch, finish):
    c = service
    c.playback_generation = 1
    clock = [100.0]
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    spawned = _press_recording(c, kodi, controller, monkeypatch, clock)
    c._session_pending = True
    first = {"media_key": "k1", "people": [{"name": "A"}], "unknown_faces": 1,
             "gallery_ready": 3, "gallery_queued": 0}
    session = {"media_key": "k1", "crew": CREW, "gallery_ready": 4, "gallery_queued": int(finish == "photos")}
    if finish == "before":
        feed(c, ("session", 1, session, None))
    feed(c, ("xray", c.generation, first, None))
    if finish != "before":
        assert panels[0].view == "analysing" and panels[0].show_now
    if finish == "timeout":
        clock[0] += 15
        c._analysing_tick()
    elif finish == "show":
        panels[0].on_show_now()
    elif finish == "error":
        feed(c, ("session", 1, None, RuntimeError("offline")))
    elif finish == "cancel":
        panels[0].close()
    if finish not in ("before", "error"):
        feed(c, ("session", 1, session, None))
    if finish in ("timeout", "error", "show"):
        assert panels[0].view == "strip" and panels[0].result["people"] == first["people"]
    elif finish == "cancel":
        assert panels[0].closed and c.overlay is None
    else:
        if finish == "photos":
            assert spawned[-1][0] == "gallery"
            feed(c, ("gallery", c.generation, {"gallery_ready": 5, "gallery_queued": 0}, None))
        assert spawned[-1][0] == "xray"
        feed(c, ("xray", c.generation, dict(first, people=[{"name": "A"}, {"name": "B"}]), None))
        assert panels[0].view == "strip" and len(panels[0].result["people"]) == 2


@pytest.mark.parametrize("known_size", [True, False])
def test_install_progress_tracks_real_work(dialogs, controller, download, monkeypatch, known_size):
    download["length"] = known_size
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new"),
                                    file_member("xray-engine/model", b"123")])
    events = []
    class Progress(controller.xbmcgui.DialogProgressBG):
        def update(self, percent, heading, message):
            events.append((percent, message.split()[0], (download["live"] / "xray-engine").read_text()))

        def close(self):
            assert controller.HOME.getProperty("XRay.Downloading") == "true"
            assert controller.HOME.getProperty("XRay.RestartEngine") == "true"

    monkeypatch.setattr(controller.xbmcgui, "DialogProgressBG", Progress)
    assert controller.install_engine(force=True) is None
    assert events[0][:2] == (75 if known_size else 0, "Downloading")
    assert [p for p, _, _ in events[1:]] == [76, 80, 88, 96, 98, 100]
    assert [s for _, s, _ in events[1:-1]] == ["Verifying", "Unpacking", "Unpacking", "Unpacking", "Installing"]
    assert all(content == "old" for _, _, content in events[:-1])
    assert events[-1][2] == "new" and not dialogs
    assert not controller.HOME.getProperty("XRay.Downloading")


def test_rejected_install_never_reports_completion(dialogs, controller, download, monkeypatch):
    download["archive"] = make_tar([file_member("xray-engine/other", b"wrong")])
    events = []
    monkeypatch.setattr(controller.xbmcgui.DialogProgressBG, "update", lambda self, percent, *_: events.append(percent))
    assert controller.install_engine(force=True)
    assert max(events) < 100 and len(dialogs) == 1
    assert not controller.HOME.getProperty("XRay.Downloading")


def test_weak_face_waits_for_photo_without_showing_a_box(progressive):
    c = progressive
    g = c.press(gallery_queued=1)
    feed(c, ("gallery", g, {"gallery_ready": 3, "gallery_queued": 1}, None))
    feed(c, ("xray", g, dict(_answer(0, queued=1), retry_with_gallery=True), None))
    assert c._analysing and not c.last_people
    c.clock[0] += 2
    c.tick()
    feed(c, ("gallery", g, {"gallery_ready": 4, "gallery_queued": 0}, None))
    feed(c, ("xray", g, _answer(1, ready=4), None))
    assert len(c.last_people) == 1 and c.captures == [None]
    assert [call[0] for call in c.calls] == ["gallery", "xray", "gallery", "xray"]


def test_late_session_invalidates_cached_cast(service):
    service._cast_cache = {"k1": {"cast": [1, 2, 3]}}
    service._remember_media(service.playback_generation, {"media_key": "k1", "cast_scope": "episode"})
    assert not getattr(service, "_cast_cache", None)


@pytest.mark.parametrize("stored, internal, selected, expected", [
    (None, True, "internal", "internal"), (None, False, "internal", "external"),
    ("screen", True, "external", "external"), ("file", True, "internal", "internal"),
    ("auto", False, "external", "external")])
def test_new_install_and_saved_defaults(kodi, monkeypatch, tmp_path, stored, internal, selected, expected):
    setup = importlib.import_module("resources.lib.first_run")
    monkeypatch.setattr(setup, "internal_usable", lambda _: internal)
    monkeypatch.setattr(setup.xbmcvfs, "translatePath", lambda _: str(tmp_path))
    kodi.settings.update(frame_source="auto", engine_mode=selected)
    if stored:
        (tmp_path / "settings.xml").write_text(
            '<settings><setting id="frame_source" default="true">' + stored + '</setting></settings>')
    setup.apply_defaults()
    assert kodi.settings["frame_source"] == (stored or "auto")
    assert kodi.settings["engine_mode"] == expected


def test_diagnostics_and_version_summary_report_external_when_internal_cannot_run(kodi, monkeypatch):
    # 1.4.3 (review D-21): e.g. Android keeps engine_mode "internal" but the controller uses External.
    home = importlib.import_module("resources.lib.home")
    diagnostics = importlib.import_module("resources.lib.diagnostics")
    url = "http://srv:8787"
    kodi.settings.update({"engine_mode": "internal", "backend_url": url, "linked_key": "t"})
    diagnostics.external_engine.remember(url, {"version": 22, "distribution": "docker"})
    addon = home.xbmcaddon.Addon()
    monkeypatch.setattr(type(addon), "getAddonInfo", lambda *_: "1.4.3")
    monkeypatch.setattr(home.urllib.request, "urlopen", lambda *_a, **_k: pytest.fail("unexpected network call"))
    monkeypatch.setattr(home, "internal_usable", lambda *_: False)
    assert home.effective_mode(addon) == "external"
    assert home.version_summary(addon, diagnostics.external_engine.snapshot(url)) == "Add-on 1.4.3 · External engine 22"
    rendered = []
    monkeypatch.setattr(home.xbmcgui.Dialog, "textviewer", lambda self, title, body: rendered.append(body),
                        raising=False)
    diagnostics.show()
    assert "External engine 22" in rendered[-1] and "Internal engine" not in rendered[-1]
    monkeypatch.setattr(home, "internal_usable", lambda *_: True)
    assert home.effective_mode(addon) == "internal"


# -- 1.4.3.2 (owner): Settings buttons return to Settings ---------------------------------------

def test_settings_buttons_open_over_settings():
    """Only the two actions that save settings themselves close Settings; the rest open over it."""
    xml = ElementTree.parse(Path(ADDON_DIR) / "resources/settings.xml")
    closing = {item.get("id") for item in xml.findall(".//setting[@type='action']")
               if item.findtext("control/close") == "true"}
    assert closing == {"manage_servers", "test_connection"}
    for name in closing:
        data = xml.find(".//setting[@id='{}']".format(name)).findtext("data")
        assert data == "SetProperty(XRay.SettingsAction,{},home)".format(name)


@pytest.mark.parametrize("action", ["manage_servers", "test_connection"])
def test_settings_action_from_the_start_page_runs_then_reopens_settings(kodi, monkeypatch, action):
    """1.4.3.1: the action once, after Settings closed (never behind the start page). 1.4.3.2: then
    Settings again, with a new Addon so it shows what the action saved; a second action chains."""
    import resources.lib.home as home
    import resources.lib.first_setup as wizard
    window = home.xbmcgui.Window(10000)
    monkeypatch.setattr(home.xbmcgui, "Window", lambda *_: window)  # one Home window, as in Kodi
    events, addons = [], []
    other = "test_connection" if action == "manage_servers" else "manage_servers"

    def open_settings(self):
        addons.append(self)
        events.append("settings")
        if len(addons) < 3:  # what each button leaves when Settings closes
            window.setProperty("XRay.SettingsAction", action if len(addons) == 1 else other)

    monkeypatch.setattr(home.xbmcaddon.Addon, "openSettings", open_settings, raising=False)
    monkeypatch.setattr(wizard, "show_servers",
                        lambda: events.append(("manage_servers", window.getProperty("XRay.SettingsAction"))))
    monkeypatch.setattr(home.checks, "run",
                        lambda: events.append(("test_connection", window.getProperty("XRay.SettingsAction"))))
    monkeypatch.setattr(home, "wait_for_engine_download", lambda *a, **k: None)
    home._open_settings()
    assert events == ["settings", (action, ""), "settings", (other, ""), "settings"]
    assert len({id(addon) for addon in addons}) == 3
    assert not window.getProperty("XRay.SettingsAction")


@pytest.mark.parametrize("home_open", [False, True])
@pytest.mark.parametrize("action", ["manage_servers", "test_connection"])
def test_service_runs_settings_action_only_when_no_start_page_waits(service, kodi, monkeypatch, home_open, action):
    import resources.lib.controller as controller
    import resources.lib.first_run as first_run
    from contextlib import contextmanager
    ran = []
    monkeypatch.setattr(controller.xbmc, "executebuiltin", lambda command: ran.append(command))

    @contextmanager
    def lock():
        yield not home_open

    monkeypatch.setattr(first_run, "native_setup_lock", lock)
    controller.HOME.setProperty("XRay.SettingsAction", action)
    service._settings_action_tick()
    if home_open:
        assert ran == [] and controller.HOME.getProperty("XRay.SettingsAction") == action
        controller.HOME.clearProperty("XRay.SettingsAction")
    else:
        assert ran == ["RunScript(script.kodi.xray,settings_action,{})".format(action)]
        assert not controller.HOME.getProperty("XRay.SettingsAction")
        service._settings_action_tick()
        assert len(ran) == 1


def test_settings_action_script_reopens_settings(kodi, monkeypatch):
    """Settings opened from Kodi's add-on screen: the service's script runs it and opens Settings."""
    import resources.lib.home as home
    import resources.lib.first_setup as wizard
    events = []
    monkeypatch.setattr(home.xbmcaddon.Addon, "openSettings", lambda _self: events.append("settings"),
                        raising=False)
    monkeypatch.setattr(wizard, "show_servers", lambda: events.append("manage_servers"))
    monkeypatch.setattr(sys, "argv", [str(Path(ADDON_DIR) / "default.py"), "settings_action", "manage_servers"])
    runpy.run_path(sys.argv[0], run_name="__main__")
    assert events == ["manage_servers", "settings"]


# -- Owner 2026-12-17: Web UI switch and Kodi's web server ----------------------------------------

@pytest.mark.parametrize("web_ui,state,detail", [
    ("true", "disabled", "Web UI · Kodi web server is off · Settings → Services → Control"),
    ("false", "disabled", "Change recognition, controls or the panel."),
    ("false", "configured", "Change recognition, controls or the panel."),
])
def test_start_page_says_where_to_turn_on_kodis_web_server(kodi, service, monkeypatch, web_ui, state, detail):
    home = importlib.import_module("resources.lib.home")
    setup = importlib.import_module("resources.lib.first_run")
    addresses = importlib.import_module("resources.lib.web_address")
    monkeypatch.setattr(home.xbmcgui, "Window", lambda *_: service.home)
    monkeypatch.setattr(home.xbmcgui, "ListItem", _HomeRow, raising=False)
    monkeypatch.setattr(home, "check", lambda *_: (None, "Ready"))
    monkeypatch.setattr(home, "version_summary", lambda *_: "")
    monkeypatch.setattr(home.maintenance, "summary", lambda: "")
    endpoint = addresses.Endpoint(state, "http://192.168.1.9:8080/addons/webinterface.xray/"
                                  if state == "configured" else None, True)
    monkeypatch.setattr(addresses, "configured_endpoint", lambda _: endpoint)
    setup.apply_defaults()
    setup.setup_progress(verified=True, expected=setup.setup_progress())
    kodi.settings["web_ui"] = web_ui
    rows = []

    def select(_dialog, heading, items, *, useDetails):
        rows.extend((item.label, item.detail) for item in items)
        return -1

    monkeypatch.setattr(home.xbmcgui.Dialog, "select", select, raising=False)
    home.show()
    assert ("Settings", detail) in rows


@pytest.mark.parametrize("http_on", [False, True])
def test_turning_the_web_ui_on_while_kodis_web_server_is_off_says_where(kodi, service, monkeypatch, http_on):
    import resources.lib.controller as controller
    addresses = importlib.import_module("resources.lib.web_address")
    monkeypatch.setattr(addresses, "configured_endpoint",
                        lambda _: addresses.Endpoint("configured" if http_on else "disabled"))
    ran = []
    monkeypatch.setattr(controller.xbmc, "executebuiltin", ran.append)
    kodi.settings["web_ui"] = "false"
    service.settings_changed()
    kodi.settings["web_ui"] = "true"
    service.settings_changed()
    service.settings_changed()  # no change: no second warning
    assert ran == ([] if http_on else ["RunScript(script.kodi.xray,web_server_warning)"])


@pytest.mark.parametrize("answer", [False, True])
def test_web_server_warning_opens_kodis_services_settings(kodi, monkeypatch, answer):
    import resources.lib.home as home
    asked, ran = [], []
    monkeypatch.setattr(home.xbmcgui.Dialog, "yesno",
                        lambda _self, *a, **k: asked.append((a, k)) or answer, raising=False)
    monkeypatch.setattr(home.xbmc, "executebuiltin", ran.append)
    monkeypatch.setattr(sys, "argv", [str(Path(ADDON_DIR) / "default.py"), "web_server_warning"])
    runpy.run_path(sys.argv[0], run_name="__main__")
    assert asked == [(("Web UI", "Enable Allow remote control via HTTP in Settings → Services → Control "
                                "to use the Web UI."), {"nolabel": "Later", "yeslabel": "Open Kodi settings"})]
    assert ran == (["ActivateWindow(ServiceSettings)"] if answer else [])


def test_web_server_warning_waits_while_the_start_page_is_open(kodi, monkeypatch):
    """Neon gate #2: the start page holds the native lock while it has Settings open and warns itself."""
    import resources.lib.first_run as first_run
    import resources.lib.home as home
    monkeypatch.setattr(home.xbmcgui.Dialog, "yesno", lambda *_a, **_k: pytest.fail("second warning"),
                        raising=False)
    monkeypatch.setattr(sys, "argv", [str(Path(ADDON_DIR) / "default.py"), "web_server_warning"])
    with first_run.native_setup_lock() as locked:
        assert locked
        runpy.run_path(sys.argv[0], run_name="__main__")


def test_service_leaves_the_web_server_warning_to_the_start_page(kodi, service, monkeypatch):
    import resources.lib.controller as controller
    import resources.lib.first_run as first_run
    addresses = importlib.import_module("resources.lib.web_address")
    monkeypatch.setattr(addresses, "configured_endpoint", lambda _: addresses.Endpoint("disabled"))
    ran = []
    monkeypatch.setattr(controller.xbmc, "executebuiltin", ran.append)
    kodi.settings["web_ui"] = "false"
    service.settings_changed()
    kodi.settings["web_ui"] = "true"
    with first_run.native_setup_lock() as locked:
        assert locked
        service.settings_changed()
    assert ran == []


@pytest.mark.parametrize("answer", [False, True])
def test_start_page_warns_itself_and_closes_over_kodis_services_settings(kodi, service, monkeypatch, answer):
    """Neon gate #2: Web UI turned on in Settings opened from the start page, Kodi's web server off."""
    home = importlib.import_module("resources.lib.home")
    setup = importlib.import_module("resources.lib.first_run")
    addresses = importlib.import_module("resources.lib.web_address")
    monkeypatch.setattr(home.xbmcgui, "Window", lambda *_: service.home)
    monkeypatch.setattr(home.xbmcgui, "ListItem", _HomeRow, raising=False)
    monkeypatch.setattr(home, "check", lambda *_: (None, "Ready"))
    monkeypatch.setattr(home, "version_summary", lambda *_: "")
    monkeypatch.setattr(home.maintenance, "summary", lambda: "")
    monkeypatch.setattr(home, "wait_for_engine_download", lambda *a, **k: None)
    monkeypatch.setattr(addresses, "configured_endpoint", lambda _: addresses.Endpoint("disabled"))
    setup.apply_defaults()
    setup.setup_progress(verified=True, expected=setup.setup_progress())
    kodi.settings["web_ui"] = "false"
    events = []
    monkeypatch.setattr(home.xbmcaddon.Addon, "openSettings",
                        lambda _self: events.append("settings") or kodi.settings.update(web_ui="true"), raising=False)
    monkeypatch.setattr(home.xbmcgui.Dialog, "yesno", lambda *_a, **_k: events.append("warning") or answer,
                        raising=False)
    monkeypatch.setattr(home.xbmc, "executebuiltin", events.append)

    def select(_dialog, _heading, items, *, useDetails):
        events.append("start page")
        return 2 if events.count("start page") == 1 else -1  # Settings, then Back

    monkeypatch.setattr(home.xbmcgui.Dialog, "select", select, raising=False)
    home.show()
    assert events == (["start page", "settings", "warning", "ActivateWindow(ServiceSettings)"] if answer
                      else ["start page", "settings", "warning", "start page"])


def test_first_setup_offers_no_phone_while_the_web_ui_is_off(kodi, monkeypatch):
    """Neon gate #3: no QR code and no web server prompt with the Web UI off."""
    hooks = importlib.import_module("resources.lib.setup_hooks")
    addresses = importlib.import_module("resources.lib.web_address")
    monkeypatch.setattr(addresses, "configured_endpoint", lambda _: pytest.fail("web server checked"))
    kodi.settings["web_ui"] = "false"
    assert hooks.phone_handoff().state == "unavailable"


def test_the_web_bridge_never_starts_while_the_web_ui_is_off(kodi, service, monkeypatch):
    """Neon gate #4: XRay.WebOff ends a bridge still serving a phone; a new one never starts."""
    import resources.lib.controller as controller
    started = []
    service._thread = lambda _target, name: started.append(name)
    kodi.settings["web_ui"] = "false"
    service.settings_changed()
    assert controller.HOME.getProperty("XRay.WebOff") == "true"
    controller.HOME.setProperty("XRay.WebStart", "true")
    service.tick()
    assert "kodi-xray-web" not in started and not controller.HOME.getProperty("XRay.WebStart")
    kodi.settings["web_ui"] = "true"
    service.settings_changed()
    assert not controller.HOME.getProperty("XRay.WebOff")
    controller.HOME.setProperty("XRay.WebStart", "true")
    service.tick()
    assert "kodi-xray-web" in started


# -- phase 5 (S2): the frame's own bytes for engines from 29, Base64 JSON for older ones ---------

@pytest.mark.parametrize("mode,version,raw", [
    ("internal", 0, False), ("internal", 28, False), ("internal", 29, True),
    ("external", None, False), ("external", 28, False), ("external", 30, True),
])
def test_the_frame_goes_raw_only_to_engines_that_take_it(service, kodi, controller, panels, monkeypatch,
                                                         mode, version, raw):
    """Internal: the engine that runs (ENGINE.version). External: the version its last session start
    reported; a custom server reports none and keeps the JSON path."""
    c, workers, sent = service, {}, []
    real_settings = c.settings
    monkeypatch.setattr(c, "settings", lambda: dict(real_settings(), api_token="t"))
    monkeypatch.setattr(c, "engine_mode", lambda: mode)
    monkeypatch.setattr(c, "_can_send", lambda: True)
    monkeypatch.setattr(controller.ENGINE, "version", version or 0, raising=False)
    monkeypatch.setattr(controller.external_engine, "snapshot", lambda _url: {"version": version})
    monkeypatch.setattr(c, "_thread", lambda target, name: workers.update({name: target}))

    class Api:
        def post(self, path, payload):
            sent.append((path, payload))
            return {"people": []}

    monkeypatch.setattr(controller, "XRayApi", lambda *_: Api())
    monkeypatch.setattr(c, "_add_portraits", lambda *_a, **_k: None)
    _press(c, kodi, controller, monkeypatch, spawn=c._spawn)
    workers.pop("kodi-xray-xray")()
    assert [path for path, _ in sent] == ["/api/v1/xray/frame/raw" if raw else "/api/v1/xray/frame"]
    assert c.last_endpoint == "/api/v1/xray/frame"  # retries decide again, for the engine of then


def test_a_kept_frame_is_sent_as_parts_without_base64_or_a_joined_copy(controller, monkeypatch):
    import base64
    from resources.lib import api as api_module

    pixels = bytearray(range(256)) * 4
    image = api_module.FrameImage(pixels)
    pixels[:] = bytes(len(pixels))  # the capture buffer is not ours
    payload = {"media": {"title": '雪 "x"'}, "width": 16, "height": 16, "image": image}
    client, calls = api_module.XRayApi("http://example.invalid", "test"), []
    monkeypatch.setattr(client, "_request", lambda method, path, body, headers:
                        calls.append((path, body, headers)) or (200, "application/json", b"{}"))
    client.post(api_module.RAW_FRAME, payload)
    path, body, headers = calls[-1]
    metadata, frame = body
    assert path == api_module.RAW_FRAME and headers["Content-Type"] == "application/octet-stream"
    assert frame == bytes(range(256)) * 4 and int(headers["X-Metadata-Length"]) == len(metadata)
    assert int(headers["Content-Length"]) == len(metadata) + len(frame)
    assert json.loads(metadata) == {"media": {"title": '雪 "x"'}, "width": 16, "height": 16}
    # An older engine later in the same press (engine restarted): the same picture as Base64.
    client.post("/api/v1/xray/frame", payload)
    assert base64.b64decode(json.loads(calls[-1][1])["image"]) == frame
    assert image._pixels is None  # one form at a time
    client.post(api_module.RAW_FRAME, payload)
    assert calls[-1][1][1] == frame and image._encoded is None
    # Anything but a kept capture never goes raw.
    client.post(api_module.RAW_FRAME, {"image": "abc"})
    assert calls[-1][0] == "/api/v1/xray/frame" and json.loads(calls[-1][1]) == {"image": "abc"}


# -- phase 5 (S1): the request leaves before the dock is built ---------------------------------

@pytest.mark.parametrize("queued,first", [(0, "xray"), (9, "gallery")])
def test_the_request_leaves_before_the_dock_opens(service, kodi, controller, panels, monkeypatch, queued, first):
    c, order = service, []
    _session(c, crew=CREW, gallery_queued=queued)
    monkeypatch.setattr(c, "_can_send", lambda: True)
    _press(c, kodi, controller, monkeypatch,
           spawn=lambda kind, generation, path, payload: order.append((kind, len(panels))))
    assert order == [(first, 0)]  # sent while no dock was there yet
    dock = panels[0]
    assert len(panels) == 1 and c.overlay is dock and dock.result["crew"] == CREW
    assert dock.result["analysing"]["text"] == "Finding faces…"
    assert c._analysing["phase"] == ("match" if first == "xray" else "check")  # the state is the request's


def test_a_request_that_cannot_leave_is_explained_in_the_dock(service, kodi, controller, panels, monkeypatch):
    """Nothing to overlap: the dock opens first, as before, and says why nothing was sent."""
    c = service
    monkeypatch.setattr(c, "_can_send", lambda: False)
    monkeypatch.setattr(c, "_restart_engine", lambda *_a, **_k: False)
    c.engine_message = "Internal engine is not ready. Try again."
    _press(c, kodi, controller, monkeypatch, spawn=c._spawn)
    assert len(panels) == 1 and panels[0].result["analysing"]["error"] == "Internal engine is not ready. Try again."


def test_a_refused_raw_frame_is_sent_once_as_json(kodi, monkeypatch):
    """An engine swapped back to an older one mid-session answers 404 to the raw path."""
    api = importlib.import_module("resources.lib.api")
    client = api.XRayApi("http://127.0.0.1:8787", "token")
    sent = []

    def request(method, path, body, headers):
        sent.append((path, headers.get("Content-Type")))
        if path == api.RAW_FRAME:
            return 404, "application/json", b'{"detail": "Not Found"}'
        return 200, "application/json", b'{"people": []}'

    monkeypatch.setattr(client, "_request", request)
    image = api.FrameImage(b"\x01\x02\x03\x04")
    assert client.post(api.RAW_FRAME, {"image": image, "width": 1, "height": 1}) == {"people": []}
    assert sent == [(api.RAW_FRAME, "application/octet-stream"), ("/api/v1/xray/frame", "application/json")]


# -- engine 30: the frame as PNG strips from an Android TV ---------------------------------------

@pytest.mark.parametrize("mode,version,android,packed", [
    ("external", 30, True, True), ("external", 29, True, False), ("external", None, True, False),
    ("external", 30, False, False), ("internal", 30, True, False),
])
def test_only_an_android_device_packs_the_frame_for_an_external_engine(service, kodi, controller, panels, monkeypatch,
                                                                       mode, version, android, packed):
    c, workers, sent = service, {}, []
    real_settings = c.settings
    monkeypatch.setattr(c, "settings", lambda: dict(real_settings(), api_token="t"))
    monkeypatch.setattr(c, "engine_mode", lambda: mode)
    monkeypatch.setattr(c, "_can_send", lambda: True)
    monkeypatch.setattr(controller.ENGINE, "version", version or 0, raising=False)
    monkeypatch.setattr(controller.external_engine, "snapshot", lambda _url: {"version": version})
    monkeypatch.setattr(c, "_thread", lambda target, name: workers.update({name: target}))
    if android:
        kodi.true.add("System.Platform.Android")

    class Api:
        def post(self, path, payload, **options):
            sent.append(options)
            return {"people": []}

    monkeypatch.setattr(controller, "XRayApi", lambda *_: Api())
    monkeypatch.setattr(c, "_add_portraits", lambda *_a, **_k: None)
    _press(c, kodi, controller, monkeypatch, spawn=c._spawn)
    workers.pop("kodi-xray-xray")()
    assert sent == [{"packed": True} if packed else {}]


def _sending(api, monkeypatch, answer):
    client, sent = api.XRayApi("http://127.0.0.1:8787", "token"), []

    def request(method, path, body, headers):
        sent.append((path, body, dict(headers)))
        return answer(path, body)

    monkeypatch.setattr(client, "_request", request)
    return client, sent


def test_a_packed_frame_is_made_once_and_described_in_the_metadata(kodi, monkeypatch):
    api, made = importlib.import_module("resources.lib.api"), []
    client, sent = _sending(api, monkeypatch, lambda *_: (200, "application/json", b"{}"))
    image = api.FrameImage(bytes(16), lambda pixels, width, height: made.append((len(pixels), width, height)) or [b"one", b"four"])
    for _ in range(2):  # a second look at the same picture, after the cast photos
        client.post(api.RAW_FRAME, {"image": image, "width": 2, "height": 2}, packed=True)
    assert made == [(16, 2, 2)]
    path, (metadata, *strips), headers = sent[-1]
    assert json.loads(metadata) == {"width": 2, "height": 2, "packed": [3, 4]} and strips == [b"one", b"four"]
    assert headers["X-Metadata-Length"] == str(len(metadata)) and headers["Content-Length"] == str(len(metadata) + 7)


@pytest.mark.parametrize("case", ["cannot pack", "older engine"])
def test_a_frame_that_cannot_go_packed_goes_as_its_own_bytes(kodi, monkeypatch, case):
    api = importlib.import_module("resources.lib.api")
    client, sent = _sending(api, monkeypatch, lambda _path, body: (
        (422, "application/json", b'{"detail": "raw frame size does not match width and height"}')
        if b"packed" in body[0] else (200, "application/json", b"{}")))
    image = api.FrameImage(bytes(16), lambda *_: None if case == "cannot pack" else [b"strip"])
    assert client.post(api.RAW_FRAME, {"image": image, "width": 2, "height": 2}, packed=True) == {}
    assert [b"packed" in body[0] for _path, body, _headers in sent] == ([False] if case == "cannot pack" else [True, False])
    assert sent[-1][1][1] == bytes(16) and sent[-1][2]["Content-Length"] == str(sum(map(len, sent[-1][1])))


def test_packing_gives_up_quietly_without_pillow_or_with_a_wrong_size(kodi, monkeypatch):
    frame_pack = importlib.import_module("resources.lib.frame_pack")
    monkeypatch.setitem(sys.modules, "PIL", None)  # an import error, as on a Kodi without it
    assert frame_pack.warm() is False and frame_pack.pack(bytes(64 * 64 * 4), 64, 64) is None
    monkeypatch.undo()
    assert frame_pack.pack(bytes(10), 64, 64) is None


@pytest.mark.parametrize("error", [KeyError("PNG"), ImportError("_imaging"), zlib.error("broken")])
def test_a_pillow_that_fails_at_the_save_costs_neither_the_press_nor_the_session(kodi, monkeypatch, error):
    frame_pack = importlib.import_module("resources.lib.frame_pack")

    def save(*_args, **_kwargs):
        raise error

    broken = types.SimpleNamespace(frombuffer=lambda *_: types.SimpleNamespace(save=save))
    monkeypatch.setattr(frame_pack, "_image", lambda: broken)
    assert frame_pack.warm() is False and frame_pack.pack(bytes(64 * 64 * 4), 64, 64) is None


# -- Opus 5.6 review, 2026-12-22 -----------------------------------------------------------------

@pytest.mark.parametrize("starts", [True, False])
def test_an_engine_replaced_during_a_press_is_asked_again(service, kodi, controller, panels, monkeypatch, starts):
    """Its dock said "Finding faces" for good: the old engine's answer is not this engine's."""
    c, sent = service, []
    c.start_engine()
    feed(c, ("engine", c.engine.serial, True, None))
    _press(c, kodi, controller, monkeypatch, spawn=lambda *a: sent.append(a))
    owner, generation = c._request_owner(), c.generation
    assert c._analysing["phase"] == "match"
    c.engine.error = None if starts else "X-Ray engine failed to start"
    c._progress = {"generation": generation, "engine": None, "portraits": None, "step": ("matching", 1, 3)}
    controller.HOME.setProperty("XRay.RestartEngine", "true")
    c.tick()
    feed(c, ("xray", generation, _answer(), None, owner))
    if not starts:
        assert c.overlay.result["analysing"] and c._analysing["close_at"]  # says why, then closes
        return
    assert c._progress is None and c.retry_pending  # nothing writes the old engine's step over it
    asked = len(sent)
    feed(c, ("engine", c.engine.serial, True, None))
    assert [entry[0] for entry in sent[asked:] if entry[0] != "session"] == ["xray"]
    feed(c, ("xray", c.generation, _answer(), None))
    assert c.overlay.view != "analysing"


@pytest.mark.parametrize("opened", [True, False])
def test_the_panel_returns_however_long_the_page_was_open(service, kodi, controller, monkeypatch, opened):
    c, clock, shown = service, [1000.0], []
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    c.overlay = types.SimpleNamespace(snapshot=lambda: {}, close=lambda: None)
    c._last_result = {"people": []}
    monkeypatch.setattr(c, "_show", shown.append)
    page = "plugin://plugin.video.example"
    c._open_videos(page + "/?x", page)
    kodi.true.add("Player.HasVideo")
    if opened:
        kodi.true.add("Window.IsActive(videos)")
        monkeypatch.setattr(controller.xbmc, "getInfoLabel", lambda _label: page + "/?x")
    c._watch_return()
    clock[0] += 60 if opened else 21
    kodi.true.discard("Window.IsActive(videos)")  # Back to Kodi's Videos menu, or it never opened
    c._watch_return()
    c._reopen_tick()
    clock[0] += 0.1
    kodi.true.add("Window.IsActive(fullscreenvideo)")  # Kodi carries the order out a moment later
    c._reopen_tick()
    assert shown == [{"people": []}]


@pytest.mark.parametrize("pauses", [True, False])
def test_video_file_asks_once_the_video_has_paused(service, kodi, controller, panels, monkeypatch, pauses):
    """Kodi can report the pause late: an answer before it was dropped and the dock stayed."""
    c, clock, asked = service, [1000.0], []
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    kodi.settings.update(frame_source="file")
    monkeypatch.setattr(controller, "play_pause", lambda _pause: None)
    monkeypatch.setattr(controller, "active_video_player_id", lambda: 1)
    monkeypatch.setattr(controller, "load_adapter", lambda: types.SimpleNamespace(
        visibility_condition=lambda: "Player.Paused"))  # the real ones ask for it too
    c._request_scene = lambda: asked.append(clock[0])
    kodi.true.add("VideoPlayer.IsFullscreen")
    kodi.true.discard("Player.Paused")
    controller.HOME.setProperty("XRay.Manual", "true")
    c.tick()
    assert c.overlay.view == "analysing"  # the dock the instant the key is pressed
    for _ in range(5):
        c.tick()
        clock[0] += 0.1
    assert not asked
    if pauses:
        kodi.true.add("Player.Paused")
        c.tick()
        assert len(asked) == 1 and c.overlay.view == "analysing"
    else:
        clock[0] += 2
        c.tick()
        assert not asked and c.overlay is None and c._pause_wait is None


def test_each_press_tries_an_engine_that_could_not_start(service, kodi, controller, panels, monkeypatch):
    c, spawn = service, service._spawn
    c.engine.error, c.engine.alive = "X-Ray engine failed to start", False
    c.start_engine()
    c.engine.error = None
    c.engine_restarted_at = -1000
    starts = c.engine.starts
    _press(c, kodi, controller, monkeypatch, spawn=spawn)
    assert c.engine.starts == starts + 1


def test_a_stalled_download_ends_with_the_service(kodi, monkeypatch):
    import http.server

    engine = importlib.import_module("resources.lib.engine")
    stalled = threading.Event()

    class Site(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.send_response(200)
            if self.path == "/sha":
                self.end_headers()
                self.wfile.write(b"0" * 64)
                return
            self.send_header("Content-Length", "100000000")
            self.end_headers()
            self.wfile.write(b"x" * 1000)
            self.wfile.flush()
            stalled.set()
            self.rfile.read(1)  # until the other side hangs up

    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    site.daemon_threads = True
    threading.Thread(target=site.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:{}".format(site.server_address[1])
    monkeypatch.setattr(engine, "engine_asset", lambda: "a")
    monkeypatch.setattr(engine, "latest_release", lambda _asset: ("engine-v99", base + "/file", base + "/sha"))
    monkeypatch.setattr(engine.space, "free", lambda *_: None)
    done = []
    worker = threading.Thread(target=lambda: done.append(engine.download_engine(lambda _percent: False)), daemon=True)
    worker.start()
    try:
        assert stalled.wait(5)
        time.sleep(0.1)
        engine.STOP.set()
        engine.end_download()
        worker.join(1.5)
        assert not worker.is_alive() and done
        engine.end_download()  # nothing open any more
    finally:
        engine.STOP.clear()
        site.shutdown()


def test_settings_from_the_start_page_keep_what_a_phone_changed(kodi, monkeypatch):
    """Settings saves every value of the Addon it was opened with: never the start page's old one."""
    import resources.lib.home as home

    pages = [home.xbmcaddon.Addon()]
    monkeypatch.setattr(home.xbmcaddon.Addon, "openSettings", lambda self: pages.append(self), raising=False)
    monkeypatch.setattr(home, "take_settings_action", lambda: "")
    monkeypatch.setattr(home, "wait_for_engine_download", lambda *_a, **_k: None)
    home.finish_setup(pages[0], "server")
    assert len(pages) == 2 and pages[1] is not pages[0]
