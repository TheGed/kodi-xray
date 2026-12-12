"""Engine start/update edge cases, actionable error toasts, session warnings and
the quiet paths that must never open a modal dialog (Kodi modules are stubbed)."""
import importlib
import io
import json
import os
import sys
import tarfile
import urllib.parse

import pytest

from test_service import cool_down_over, feed, kodi, ready, service  # noqa: F401  (fixtures)


@pytest.fixture
def controller(service):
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
    monkeypatch.setattr(engine, "platform_key", lambda: "android")
    assert not engine.internal_usable("/x")


@pytest.mark.parametrize("platform_name, machine, asset", [
    ("linux", "x86_64", "xray-engine-linux-x86_64.tar.gz"),
    ("windows", "AMD64", "xray-engine-windows-x86_64.tar.gz"),
    ("windows", "ARM64", None),
    ("linux", "aarch64", "xray-engine-linux-aarch64.tar.gz"),
    ("linux", "armv7l", None),
    ("android", "aarch64", None),
    ("android", "x86_64", None),
    ("macos", "x86_64", None),
])
def test_engine_build_per_device(kodi, monkeypatch, platform_name, machine, asset):
    import platform

    engine = importlib.import_module("resources.lib.engine")
    monkeypatch.setattr(engine, "platform_key", lambda: platform_name)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    assert engine.engine_asset() == asset


def test_no_engine_for_this_device_is_external_with_one_toast_per_session(service, kodi, controller,
                                                                           monkeypatch):
    monkeypatch.setattr(controller, "internal_usable", lambda *_: False)
    kodi.settings["backend_url"] = "http://server:8000/"
    c = service
    assert c.engine_mode() == "external"
    assert c.settings()["backend_url"] == "http://server:8000"
    assert c.start_engine() is False and c.engine.starts == 0
    assert len(kodi.toasts) == 1 and "No face engine for this device" in kodi.toasts[0]
    again = controller.Controller()  # the service restarted in the same Kodi session
    again.start_engine()
    kodi.settings["engine_port"] = "8790"
    c.start_engine()
    assert len(kodi.toasts) == 1


# -- 5. actionable error toasts (external server) -------------------------------

@pytest.mark.parametrize("error, message", [
    (dict(message="x", refused=True), "Can\u2019t reach your X-Ray server. Check the server address."),
    (dict(message="x", kind="unreachable"), "Can\u2019t reach your X-Ray server. Check the server address."),
    (dict(message="x", status=401), "Your X-Ray server rejected the access token."),
    (dict(message="x", kind="timeout"), "The X-Ray server took too long. Try a longer timeout."),
    (dict(message="x", status=422), "The server can\u2019t read this picture source. Set Picture source to Screen."),
    (dict(message="x", kind="token"), "Enter your server\u2019s access token in Settings."),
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
    kodi.settings.update(engine_mode="external", backend_url="http://server:8000", api_token="tok")
    monkeypatch.setattr(controller, "current_media", lambda **_: {"title": "Film"})
    spawned = []
    service._spawn = lambda kind, generation, path, payload: spawned.append(generation)
    service.spawned = spawned
    return service


def test_session_is_not_started_without_a_server_or_for_live_tv(session, kodi, controller, monkeypatch):
    c = session
    kodi.settings["api_token"] = ""
    c.session_start()
    kodi.settings.update(api_token="tok", backend_url="")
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
    assert service._load_cast("movie:1") == {"cast": [1]}
    assert seen["timeout"] <= 3


# -- 9. one toast per press ------------------------------------------------------

def test_press_shows_only_analysing(service, kodi, controller, monkeypatch):
    c = service
    kodi.true |= {"VideoPlayer.IsFullscreen"}
    monkeypatch.setattr(controller, "active_video_player_id", lambda: 1)
    monkeypatch.setattr(controller, "capture_video", lambda: (b"\0" * 16, 2, 2))
    monkeypatch.setattr(controller, "current_media", lambda **_: {"title": "Film"})
    monkeypatch.setattr(controller, "playback_position", lambda: 1.0)
    monkeypatch.setattr(controller, "video_color", lambda: "sdr")
    c._spawn = lambda *_: None
    c.manual_trigger()
    assert c.toasts == ["Analysing faces\u2026"]


@pytest.mark.parametrize("surface, toast", [
    (True, "Kodi can\u2019t capture video played with MediaCodec (Surface). "
           "Set Picture source to Video file, or turn Surface off."),
    (False, "Couldn\u2019t capture the frame"),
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
    assert c.toasts[-1] == toast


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
    monkeypatch.setattr(controller, "load_adapter", lambda: _Adapter())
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


# -- 12. timeout setting is at least 1 s -------------------------------------------

@pytest.mark.parametrize("value, expected", [("0", 1.0), ("-3", 1.0), ("", 10.0), ("abc", 10.0), ("12", 12.0)])
def test_timeout_setting_is_clamped(service, kodi, value, expected):
    kodi.settings["timeout"] = value
    assert service.settings()["timeout"] == expected


# -- 13. manual run without the service ---------------------------------------------

def test_manual_run_without_service_only_says_so(service, kodi, controller, monkeypatch):
    monkeypatch.setattr(controller, "Controller", lambda: pytest.fail("no second controller"))
    controller.run_manual()
    assert kodi.toasts == ["X-Ray service isn\u2019t running. Restart Kodi or re-enable the add-on."]
    controller.HOME.setProperty("XRay.Service", "true")
    controller.run_manual()
    assert controller.HOME.getProperty("XRay.Manual") == "true" and len(kodi.toasts) == 1


# -- 14. setting name in the person-page toasts -------------------------------------

def test_missing_app_toast_names_the_setting(service):
    assert service._missing("plugin.video.fen", "Fen") is True
    assert service.toasts == ["Fen isn\u2019t installed: change \u201cWhen I select a person\u201d in the settings"]


# -- 8. engine download: cancel is quiet, never a modal on abort ---------------------

@pytest.fixture
def dialogs(service, kodi, controller, monkeypatch):
    shown = []

    class Progress:
        def create(self, *_):
            pass

        def update(self, *_):
            pass

        def iscanceled(self):
            return False

        def close(self):
            pass

    controller.xbmcgui.DialogProgress = Progress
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


def test_archive_with_pyinstaller_library_links_installs(download):
    """The real engine build links _internal/lib.so to pkg.libs/lib.so (engine-v6 has 17)."""
    link = tarfile.TarInfo("xray-engine/_internal/libz.so")
    link.type, link.linkname = tarfile.SYMTYPE, "numpy.libs/libz.so"
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new"),
                                    file_member("xray-engine/_internal/numpy.libs/libz.so", b"lib"), (link, None)])
    state, message = download["engine"].download_engine(force=True)
    assert state == "installed", message
    assert (download["live"] / "xray-engine").read_bytes() == b"new"
    assert (download["live"] / "_internal" / "libz.so").read_bytes() == b"lib"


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


# -- F5 before the cast photos are in: a loading panel that asks again --------------

class _Adapter:
    @staticmethod
    def visibility_condition():
        return "Player.Paused"


class _LoadingPanel:
    def __init__(self, result):
        self.result, self.closed, self.view = result, False, "loading" if result.get("loading") else "strip"
        self.updates = []

    def show(self):
        pass

    def activate(self, *_args):
        pass

    def update_loading(self, ready, queued):
        self.updates.append((ready, queued))

    def close(self):
        self.closed = True


def test_early_press_shows_loading_then_the_panel_once_photos_are_in(service, controller, monkeypatch):
    c = service
    panels, shown, spawned = [], [], []
    monkeypatch.setattr(controller, "create_overlay", lambda result, *_: panels.append(_LoadingPanel(result)) or panels[-1])
    monkeypatch.setattr(controller, "load_adapter", lambda: _Adapter())
    c._show = shown.append
    c._spawn = lambda kind, generation, path, payload: spawned.append((kind, path, payload))
    c.generation, c.last_payload = 7, {"frame": 1}
    feed(c, ("xray", 7, {"people": [], "gallery_ready": 3, "gallery_queued": 9}, None))
    assert len(panels) == 1 and panels[0].result["loading"] == (3, 9) and not shown
    c.overlay = panels[0]
    c.loading["next_at"] = 0  # a few seconds later
    c.tick()
    assert spawned == [("xray", "/api/v1/xray/frame", {"frame": 1})]
    feed(c, ("xray", 7, {"people": [], "gallery_ready": 8, "gallery_queued": 4}, None))
    assert panels[0].updates == [(8, 4)] and len(panels) == 1
    feed(c, ("xray", 7, {"people": [{"name": "A"}], "gallery_ready": 12, "gallery_queued": 0}, None))
    assert shown and shown[-1]["people"] == [{"name": "A"}] and c.loading is None


def test_show_now_opens_what_there_is_and_progress_toasts_can_be_turned_off(service, controller, kodi,
                                                                           monkeypatch):
    c = service
    panels, shown = [], []
    monkeypatch.setattr(controller, "create_overlay", lambda result, *_: panels.append(_LoadingPanel(result)) or panels[-1])
    monkeypatch.setattr(controller, "load_adapter", lambda: _Adapter())
    c._show = shown.append
    c.generation, c.last_payload = 2, {"frame": 1}
    feed(c, ("xray", 2, {"people": [{"name": "B"}], "gallery_ready": 1, "gallery_queued": 5}, None))
    panels[0].on_show_now()
    assert shown[-1]["people"] == [{"name": "B"}] and c.loading is None
    before = len(kodi.toasts)
    kodi.settings["progress_toasts"] = "false"
    c._notify("Getting cast photos (5)…", progress=True)
    c._notify("Face analysis failed", warning=True)
    assert len(kodi.toasts) == before + 1 and "failed" in kodi.toasts[-1]


def test_open_panel_waits_in_short_slices_so_keys_land_sooner(controller):
    waits = []

    class Monitor:
        def waitForAbort(self, seconds):
            waits.append(seconds)
            return False

    assert controller._wait(Monitor(), False) is False and waits == [0.1]
    waits.clear()
    assert controller._wait(Monitor(), True) is False and waits == [0.02] * 5


# -- storage: clear saved data / remove the engine -----------------------------------

def test_service_stops_the_engine_then_deletes_and_answers(service, controller, kodi, monkeypatch, tmp_path):
    maintenance = importlib.import_module("resources.lib.maintenance")
    monkeypatch.setattr(maintenance, "_base", lambda: str(tmp_path))
    for folder in ("engine-data", "portraits", "engine/xray-engine"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "f.bin").write_bytes(b"x" * 2048)
    assert maintenance.size("clear_data") == 4096 and maintenance.size("remove_engine") == 2048
    assert "Face engine 2 KB" in maintenance.summary()
    order = []
    monkeypatch.setattr(controller.ENGINE, "stop", lambda wait=0.5: order.append("stop"), raising=False)
    real = maintenance.perform
    monkeypatch.setattr(maintenance, "perform", lambda action: (order.append(action), real(action)))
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


# -- automatic engine update -------------------------------------------------------

def test_engine_updates_itself_while_nothing_plays_and_restarts_after(service, controller, kodi, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(service, "engine_mode", lambda: "internal")
    monkeypatch.setattr(controller, "installed_version", lambda: "engine-v8")
    playing = [None]
    monkeypatch.setattr(controller, "active_video_player_id", lambda: playing[0])
    calls = []

    def fake_download(progress, force=False):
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
    assert kodi.toasts == ["12 Years a Slave isn\u2019t in your library"]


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
    assert c.load_person_info("tmdb:5294", "Chiwetel Ejiofor") == {"name": "Chiwetel Ejiofor"}
    assert asked == ["/api/v1/people/tmdb:5294/info?name=Chiwetel+Ejiofor&exclude=movie%3A286217"]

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
    seen = {"ok": [], "builtins": [], "served": b"", "mode": 0}
    xbmc, xbmcgui, xbmcaddon = (sys.modules[n] for n in ("xbmc", "xbmcgui", "xbmcaddon"))
    monkeypatch.setattr(xbmcgui.Dialog, "ok", lambda self, _h, text: seen["ok"].append(text), raising=False)
    monkeypatch.setattr(xbmc, "executebuiltin", lambda command, *_: seen["builtins"].append(command))
    monkeypatch.setattr(xbmc, "executeJSONRPC",
                        lambda *_: json.dumps({"result": {"value": seen["mode"]}}))
    monkeypatch.setattr(xbmcaddon.Addon, "getAddonInfo",
                        lambda self, key: "0.9.14" if key == "version" else "", raising=False)

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def urlopen(request, timeout=0):
        assert request.full_url == updates.ADDONS_XML and timeout
        if seen["served"] is None:
            raise OSError("offline")
        return Response(seen["served"])

    monkeypatch.setattr(updates.urllib.request, "urlopen", urlopen)
    kodi.true.add("System.HasAddon(repository.kodi-xray)")
    seen["updates"] = updates
    return seen


def served(version):
    return ('<?xml version="1.0"?><addons><addon id="repository.kodi-xray" version="1.0.1"/>'
            '<addon id="script.kodi.xray" name="Kodi X-Ray" version="{}"/></addons>'.format(version)).encode()


def test_check_for_updates_up_to_date_asks_kodi_nothing(updater):
    updater["served"] = served("0.9.14")
    assert updater["updates"].run() is False
    assert updater["ok"] == ["Kodi X-Ray is up to date (0.9.14)."] and updater["builtins"] == []
    updater["served"] = served("0.9.9")  # an older listing (Kodi's cache, a slow CDN) is never a "downgrade"
    assert updater["updates"].run() is False and updater["builtins"] == []


def test_check_for_updates_lets_kodi_install_a_newer_version(updater):
    updater["served"] = served("0.9.15")
    assert updater["updates"].run() is True  # the menu closes while Kodi replaces the add-on
    assert updater["builtins"] == ["UpdateAddonRepos"]
    assert "0.9.15 is available (you have 0.9.14)" in updater["ok"][0] and "normally installs it" in updater["ok"][0] and "choose Update" in updater["ok"][0]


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


def test_start_page_fits_without_scrolling(kodi):
    """Owner, 2026-12-12: Check for Updates made the start page scroll; it keeps five rows."""
    home = importlib.import_module("resources.lib.home")
    rows = home.menu_rows(None, "Ready", "F4", "120 MB", "0.9.16")
    assert len(rows) == home.MENU_ROWS == 5
    assert [r[1] for r in rows] == ["Status", "How to Use X-Ray", "Settings", "Storage", "Check for Updates"]
    assert rows[1][2] == "Press F4 while a video plays." and "0.9.16" in rows[4][2]
    rows = home.menu_rows("key", "Add your TMDb key.", None, "", "0.9.16")
    assert rows[0][:2] == ("setup", "Finish Setup") and "Settings \u2192 Playback" in rows[1][2]


# -- free space: X-Ray never fills the device ------------------------------------------

def _free(monkeypatch, left):
    space = importlib.import_module("resources.lib.space")
    monkeypatch.setattr(space, "free", lambda path=None: left)
    return space


def test_engine_install_is_refused_when_space_is_short(download, monkeypatch):
    _free(monkeypatch, 200 << 20)
    download["archive"] = make_tar([file_member("xray-engine/xray-engine", b"new")])
    state, message = download["engine"].download_engine(force=True)
    assert state == "error" and message.startswith("Not enough free space for the face engine")
    assert "200 MB is free" in message
    assert (download["live"] / "xray-engine").read_text() == "old"  # the old engine stays
    assert [p.name for p in download["live"].parent.iterdir()] == ["xray-engine"]  # no download left behind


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


def test_no_engine_ping_while_an_update_swaps_it(service, monkeypatch):
    c = service
    controller = importlib.import_module("resources.lib.controller")
    c.engine_live, c.engine_starting, c.engine_failures, c.next_ping = True, False, 0, 0
    monkeypatch.setattr(c, "engine_mode", lambda: "internal")
    controller.HOME.setProperty("XRay.Downloading", "true")
    try:
        c._ping_engine()
    finally:
        controller.HOME.clearProperty("XRay.Downloading")
    assert c.next_ping == 0 and c.results.empty()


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
