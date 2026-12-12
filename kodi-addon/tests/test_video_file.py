"""Picture source: Video file. The add-on serves the playing video from Kodi (xbmcvfs) to the
face engine; the setting switches it strictly on or off."""
import http.client
import importlib
import os
import time

import pytest

from test_service import kodi, service  # noqa: F401  (fixtures)


class VfsFile:
    """xbmcvfs.File over a real file (Kodi's own reads SMB, NFS, ... the same way)."""

    opened = []

    def __init__(self, path):
        self.handle = open(path, "rb")
        VfsFile.opened.append(path)

    def size(self):
        return os.fstat(self.handle.fileno()).st_size

    def seek(self, offset, whence=0):
        return self.handle.seek(offset, whence)

    def readBytes(self, count):
        return bytearray(self.handle.read(count))

    def close(self):
        self.handle.close()


@pytest.fixture
def files(kodi, monkeypatch, tmp_path):
    import sys

    monkeypatch.setattr(sys.modules["xbmcvfs"], "File", VfsFile, raising=False)
    module = importlib.import_module("resources.lib.fileserver")
    server = module.FileServer()
    video = tmp_path / "film.mkv"
    video.write_bytes(bytes(range(256)) * 4096)  # 1 MiB, every byte tells its offset
    yield module, server, video
    server.stop()


def get(port, path, headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("GET", path, headers=headers or {})
    response = connection.getresponse()
    body = response.read()
    connection.close()
    return response.status, dict(response.getheaders()), body


def test_serves_only_the_shared_video_with_ranges(files):
    _module, server, video = files
    server.start("127.0.0.1")
    address, port = server.share(str(video))
    status, headers, body = get(port, address)
    assert status == 200 and body == video.read_bytes() and headers["Accept-Ranges"] == "bytes"
    # Said out loud, or FFmpeg reuses the closed connection and reads the film from the start.
    assert headers["Connection"] == "close"
    status, headers, body = get(port, address, {"Range": "bytes=1000-1999"})
    assert status == 206 and body == video.read_bytes()[1000:2000]
    assert headers["Content-Range"] == "bytes 1000-1999/1048576"
    status, _headers, body = get(port, address, {"Range": "bytes=1048000-"})
    assert status == 206 and body == video.read_bytes()[1048000:]
    assert get(port, address, {"Range": "bytes=2000000-"})[0] == 416
    assert get(port, "/wrong/video")[0] == 404
    assert get(port, address + "x")[0] == 404


def test_a_new_video_or_a_stop_ends_the_old_address(files):
    _module, server, video = files
    server.start("127.0.0.1")
    first, port = server.share(str(video))
    assert server.share(str(video))[0] == first  # same video: same address
    other = video.with_name("other.mkv")
    other.write_bytes(b"x" * 100)
    second, _port = server.share(str(other))
    assert second != first and get(port, first)[0] == 404 and get(port, second)[0] == 200
    server.unshare()
    assert get(port, second)[0] == 404


def test_one_open_file_serves_every_range_of_the_same_video(files, monkeypatch):
    """Option A (owner, 2026-12-12): FFmpeg asks for several ranges per frame; the file is opened
    once for them, not once per range (each open is a round trip to the NAS)."""
    module, server, video = files
    VfsFile.opened.clear()
    server.start("127.0.0.1")
    address, port = server.share(str(video))
    # 0 after another range too: the kept handle is still where that range ended (CB1, 2026-12-12)
    for first in (0, 900000, 4096, 0, 512000, 0):
        status, _headers, body = get(port, address, {"Range": "bytes={}-{}".format(first, first + 9)})
        assert status == 206 and list(body) == [(first + i) % 256 for i in range(10)]
    assert VfsFile.opened == [str(video)]
    for _ in range(100):  # the handle comes back just after the last byte is sent
        if server._idle is not None:
            break
        time.sleep(0.01)
    clock = [time.monotonic() + module.IDLE_CLOSE + 1]  # a minute later: closed, opened again
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    server.tidy()
    assert get(port, address, {"Range": "bytes=0-9"})[0] == 206 and len(VfsFile.opened) == 2
    other = video.with_name("other.mkv")
    other.write_bytes(b"y" * 100)
    second, _port = server.share(str(other))  # a new video: the old handle goes
    assert server._idle is None
    assert get(port, second)[2] == b"y" * 100 and VfsFile.opened[-1] == str(other)


@pytest.mark.parametrize("client, ok", [
    ("127.0.0.1", True), ("192.168.1.150", True), ("10.0.0.7", True), ("100.89.103.37", True),  # Tailscale
    ("::ffff:192.168.1.150", True), ("8.8.8.8", False), ("::ffff:8.8.8.8", False), ("2a00:1450::1", False)])
def test_the_random_address_is_the_key_and_never_from_the_internet(files, client, ok):
    _module, server, video = files
    server.start("127.0.0.1")
    address, _port = server.share(str(video))
    assert (server.share_for(client, address) == str(video)) is ok
    assert server.share_for(client, "/guess/video") is None


def test_stop_closes_the_port(files):
    _module, server, video = files
    server.start("127.0.0.1")
    _address, port = server.share(str(video))
    server.stop()
    assert not server.running()
    with pytest.raises(OSError):
        get(port, "/x")
    with pytest.raises(RuntimeError):
        server.share(str(video))


def test_the_engine_reads_a_frame_through_it(files, tmp_path):
    """End to end on this machine: the engine's own reader against the add-on's server."""
    stream = pytest.importorskip("xray.media.stream")
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    _module, server, _video = files
    video = tmp_path / "film.avi"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 10, (160, 120))
    for n in range(60):
        writer.write(np.full((120, 160, 3), 20 + 3 * n, dtype=np.uint8))
    writer.release()
    server.start("127.0.0.1")
    address, port = server.share(str(video))
    frame = stream.frame_from_url("http://127.0.0.1:{}{}".format(port, address), 4.0)
    assert abs(float(frame.mean()) - (20 + 3 * 40)) < 3


# -- the setting ------------------------------------------------------------------

class Files:
    def __init__(self):
        self.calls = []
        self.shared = None

    def start(self, bind):
        self.calls.append(("start", bind))

    def stop(self):
        self.calls.append(("stop",))

    def unshare(self):
        self.calls.append(("unshare",))

    def share(self, path):
        self.shared = path
        return "/token/video", 40123

    def tidy(self):
        pass


@pytest.fixture
def controller(service, kodi, monkeypatch):
    module = importlib.import_module("resources.lib.controller")
    files = Files()
    monkeypatch.setattr(module, "FILES", files)
    monkeypatch.setattr(module, "engine_version_number", lambda *_: 13)
    monkeypatch.setattr(module, "playback_position", lambda: 61.5)
    monkeypatch.setattr(module, "video_color", lambda: "sdr")
    monkeypatch.setattr(module, "current_media", lambda include_file=True: dict(
        {"media_type": "movie", "title": "Dune"}, **({"file": "smb://nas/films/Dune.mkv"} if include_file else {})))
    sent = []
    monkeypatch.setattr(service, "_spawn", lambda kind, generation, path, payload: sent.append((kind, path, payload)))
    monkeypatch.setattr(service, "_live_tv", lambda: False)
    from test_service_fixes import AnalysingPanel, _PanelAdapter
    monkeypatch.setattr(module, "create_overlay", lambda result, *_: AnalysingPanel(result))
    monkeypatch.setattr(module, "load_adapter", lambda: _PanelAdapter())
    return module, service, files, sent


@pytest.mark.parametrize("mode, bind", [("internal", "127.0.0.1"), ("external", "0.0.0.0")])
def test_the_file_server_runs_exactly_while_the_setting_is_video_file(controller, kodi, mode, bind):
    _module, c, files, _sent = controller
    kodi.settings["engine_mode"] = mode
    kodi.settings["frame_source"] = "file"
    c.sync_file_server()
    assert files.calls == [("start", bind)]
    kodi.settings["frame_source"] = "screen"
    c.sync_file_server()
    assert files.calls[-1] == ("stop",)
    kodi.settings["frame_source"] = ""  # never set: Screen
    c.sync_file_server()
    assert files.calls[-1] == ("stop",)


def test_video_file_asks_the_engine_to_read_the_file(controller, kodi):
    module, c, files, sent = controller
    kodi.settings["engine_mode"] = "internal"
    kodi.settings["frame_source"] = "file"
    module.Controller._request_scene(c)
    assert files.shared == "smb://nas/films/Dune.mkv"
    kind, path, payload = sent[-1]
    assert (kind, path) == ("xray", "/api/v1/xray/video")
    assert payload["video_url"] == "http://127.0.0.1:40123/token/video"
    assert payload["playback"] == {"position": 61.5} and payload["color"] == "sdr"
    assert "file" not in payload["media"]  # the path (it can hold a password) never leaves Kodi


def test_video_file_on_a_server_uses_this_device_address(controller, kodi, monkeypatch):
    module, c, files, sent = controller
    kodi.settings.update(engine_mode="external", frame_source="file",
                         backend_url="http://192.168.1.160:8787", api_token="t" * 32)
    monkeypatch.setattr(module, "kodi_address", lambda url: "192.168.1.200")
    module.Controller._request_scene(c)
    assert files.shared == "smb://nas/films/Dune.mkv"
    assert sent[-1][2]["video_url"] == "http://192.168.1.200:40123/token/video"


def test_screen_never_touches_the_file(controller, kodi, monkeypatch):
    module, c, files, sent = controller
    kodi.settings["frame_source"] = "screen"
    captured = []
    monkeypatch.setattr(c, "_capture_and_send", lambda: captured.append(True))
    module.Controller._request_scene(c)
    assert captured == [True] and files.shared is None and ("stop",) in files.calls
    assert not [s for s in sent if s[1] == "/api/v1/xray/video"]


def test_an_old_engine_says_so_instead_of_falling_back(controller, kodi, monkeypatch):
    module, c, files, sent = controller
    kodi.settings.update(engine_mode="internal", frame_source="file")
    monkeypatch.setattr(module, "engine_version_number", lambda *_: 12)
    module.Controller._request_scene(c)
    assert sent == [] and files.shared is None
    assert any("newer face engine" in told for told in c.told) and not kodi.toasts


def test_session_start_never_sends_the_file_path(controller, kodi):
    module, c, _files, sent = controller
    kodi.settings.update(engine_mode="internal", frame_source="file")
    c.session_start()
    assert sent and "file" not in sent[-1][2]["media"]


@pytest.mark.parametrize("status, text", [(502, "couldn’t read the video"), (404, "newer X-Ray server")])
def test_video_file_errors_say_what_to_do(controller, kodi, status, text):
    module, c, _files, _sent = controller
    kodi.settings.update(engine_mode="external", frame_source="file")
    error = module.ApiError("x", status=status)
    assert text in c._error_message(error, "default")


def test_video_file_requests_wait_at_least_30_seconds(controller, kodi, monkeypatch):
    module, c, _files, _sent = controller
    kodi.settings.update(engine_mode="external", api_token="t" * 32, timeout="10")
    seen = []

    class Api:
        def __init__(self, _url, _token, timeout):
            seen.append(timeout)

        def post(self, _path, _payload):
            return {"people": []}

    monkeypatch.setattr(module, "XRayApi", Api)
    monkeypatch.setattr(c, "_thread", lambda target, name: target())
    module.Controller._spawn(c, "xray", c.generation, "/api/v1/xray/video", {})
    module.Controller._spawn(c, "xray", c.generation, "/api/v1/xray/frame", {})
    requests = seen[0::2]  # each request is followed by its progress watcher (2 s looks)
    assert seen[1::2] == [2, 2]
    assert requests[0] >= 30 and requests[1] == c.settings()["timeout"]


def test_a_kept_handle_that_cannot_seek_is_replaced(files):
    """A NAS that dropped the connection: the kept handle's seek fails; a new one serves the range."""
    _module, server, video = files
    VfsFile.opened.clear()
    server.start("127.0.0.1")
    address, port = server.share(str(video))
    assert get(port, address, {"Range": "bytes=500-509"})[0] == 206
    for _ in range(100):
        if server._idle is not None:
            break
        time.sleep(0.01)
    server._idle[1].seek = lambda *_: -1
    status, _headers, body = get(port, address, {"Range": "bytes=0-9"})
    assert status == 206 and list(body) == list(range(10)) and len(VfsFile.opened) == 2


def test_a_range_is_never_served_from_the_wrong_offset(files, monkeypatch):
    """Review #11: the replacement handle's seek failed too, and the range was sent from byte 0
    under a 206 for the asked range. Now the request fails and the new handle is closed."""
    _module, server, video = files
    VfsFile.opened.clear()
    closed = []
    server.start("127.0.0.1")
    address, port = server.share(str(video))
    assert get(port, address, {"Range": "bytes=500-509"})[0] == 206
    for _ in range(100):
        if server._idle is not None:
            break
        time.sleep(0.01)
    monkeypatch.setattr(VfsFile, "seek", lambda self, *_: -1)
    real_close = VfsFile.close
    monkeypatch.setattr(VfsFile, "close", lambda self: (closed.append(self), real_close(self)))
    status, _headers, body = get(port, address, {"Range": "bytes=1000-1009"})
    assert status == 500 and body == b""
    assert len(VfsFile.opened) == 2 and len(closed) == 2  # the kept handle and its replacement


def test_a_caller_that_sends_nothing_is_dropped(files, monkeypatch):
    """Review #12: no deadline: a connection that never sent its request held a thread forever."""
    import socket

    module, server, video = files
    monkeypatch.setattr(module._Handler, "timeout", 0.5, raising=False)
    server.start("127.0.0.1")
    _address, port = server.share(str(video))
    with socket.create_connection(("127.0.0.1", port), timeout=5) as silent:
        started = time.monotonic()
        assert silent.recv(10) == b""  # closed by the server
        assert time.monotonic() - started < 4


def test_connections_past_the_limit_are_refused(files, monkeypatch):
    import socket

    module, server, video = files
    monkeypatch.setattr(module._Server, "MAX_CONNECTIONS", 2, raising=False)
    server.start("127.0.0.1")
    address, port = server.share(str(video))
    held = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(2)]
    time.sleep(0.3)
    with socket.create_connection(("127.0.0.1", port), timeout=5) as third:
        assert third.recv(10) == b""  # refused: closed at once
    for sock in held:
        sock.close()
    time.sleep(0.3)
    assert get(port, address, {"Range": "bytes=0-9"})[0] == 206  # slots come back
