"""Picture source: Video file. The add-on serves the playing video from Kodi (xbmcvfs) to the
Internal engine; Automatic only starts it on demand."""
import http.client
import importlib
import os
import time

import pytest

from test_service import feed, kodi, service  # noqa: F401  (fixtures)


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
        if server._idle:
            break
        time.sleep(0.01)
    clock = [time.monotonic() + module.IDLE_CLOSE + 1]  # a minute later: closed, opened again
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    server.tidy()
    # 1.2.0: a range already in memory needs no open handle at all
    assert get(port, address, {"Range": "bytes=0-9"})[0] == 206 and len(VfsFile.opened) == 1
    other = video.with_name("other.mkv")
    other.write_bytes(b"y" * 100)
    second, _port = server.share(str(other))  # a new video: the old handle goes
    assert not server._idle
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
        self._epoch = 0

    def epoch(self):
        self._epoch += 1
        return self._epoch

    def start(self, bind):
        self.calls.append(("start", bind))

    def stop(self):
        self.calls.append(("stop",))

    def unshare(self):
        self.calls.append(("unshare",))

    def share(self, path, epoch=None):
        if epoch is not None and epoch != self._epoch:
            return None
        self.shared = path
        return "/token/video", 40123

    def running(self):
        return any(call[0] == "start" for call in self.calls)

    def prefetch(self, path):
        self.calls.append(("prefetch", path))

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
def test_the_file_server_runs_exactly_while_the_setting_is_video_file(controller, kodi, mode, bind, monkeypatch):
    module, c, files, _sent = controller
    kodi.settings["engine_mode"] = mode
    kodi.settings["frame_source"] = "file"
    playing = [None]
    monkeypatch.setattr(module, "active_video_player_id", lambda: playing[0])
    c.sync_file_server()
    assert files.calls == [("stop",)]  # 1.2.0: nothing listens while nothing plays
    playing[0] = 1
    c.sync_file_server()
    assert files.calls[-1] == ("start", bind)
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


def test_video_file_debug_timing_keeps_press_time_when_dock_reopens(controller, kodi, monkeypatch):
    module, c, _files, sent = controller
    kodi.settings.update(frame_source="file", debug_logging="true")
    kodi.true |= {"VideoPlayer.IsFullscreen", "Player.Paused"}
    clock, logs = [100.0], []
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(module, "active_video_player_id", lambda: 1)
    monkeypatch.setattr(module.xbmc, "log", lambda message, *_: logs.append(message))
    monkeypatch.setattr(c, "_request_scene", c._request_from_file)
    c.manual_trigger()
    clock[0] += 0.25
    c.tick()
    assert sent[-1][1] == "/api/v1/xray/video"
    clock[0] += 0.5
    feed(c, ("xray", c.generation, {"people": []}, None))
    summary, = [line for line in logs if "final stages" in line]
    assert summary.startswith("Kodi X-Ray: file final stages (ms), prepare=250.0, capture=0.0, ")
    assert "Kodi X-Ray: file final panel 750 ms, people=0, analyses=1" in logs


def test_video_file_on_a_server_uses_this_device_address(controller, kodi, monkeypatch):
    module, c, files, sent = controller
    kodi.settings.update(engine_mode="external", frame_source="file",
                         backend_url="http://192.168.1.160:8787", linked_key="t" * 32)
    monkeypatch.setattr(module, "kodi_address", lambda url: "192.168.1.200")
    module.Controller._request_scene(c)
    assert files.shared == "smb://nas/films/Dune.mkv"
    assert [(kind, path) for kind, path, _ in sent] == [
        ("session", "/api/v1/session/start"), ("xray", "/api/v1/xray/video"),
    ]
    assert sent[0][2]["media"] == {"media_type": "movie", "title": "Dune"}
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
    assert any("newer Internal engine" in told for told in c.told) and not kodi.toasts


def test_session_start_never_sends_the_file_path(controller, kodi):
    module, c, _files, sent = controller
    kodi.settings.update(engine_mode="internal", frame_source="file")
    c.engine_live = True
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
    kodi.settings.update(engine_mode="external", linked_key="t" * 32, timeout="10")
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


def test_a_kept_handle_that_cannot_seek_is_replaced(files, monkeypatch):
    """A NAS that dropped the connection: the kept handle's seek fails; a new one serves the range."""
    module, server, video = files
    monkeypatch.setattr(module, "CACHE_BYTES", 0)  # every range from the file, not from memory
    VfsFile.opened.clear()
    server.start("127.0.0.1")
    address, port = server.share(str(video))
    assert get(port, address, {"Range": "bytes=500-509"})[0] == 206
    for _ in range(100):
        if server._idle:
            break
        time.sleep(0.01)
    server._idle[0][1].handle.seek = lambda *_: -1
    status, _headers, body = get(port, address, {"Range": "bytes=0-9"})
    assert status == 206 and list(body) == list(range(10)) and len(VfsFile.opened) == 2


def test_a_range_is_never_served_from_the_wrong_offset(files, monkeypatch):
    """Review #11: the replacement handle's seek failed too, and the range was sent from byte 0
    under a 206 for the asked range. Now the request fails and the new handle is closed."""
    module, server, video = files
    monkeypatch.setattr(module, "CACHE_BYTES", 0)
    VfsFile.opened.clear()
    closed = []
    server.start("127.0.0.1")
    address, port = server.share(str(video))
    assert get(port, address, {"Range": "bytes=500-509"})[0] == 206
    for _ in range(100):
        if server._idle:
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


class CountingFile(VfsFile):
    seeks = []
    reads = []

    def seek(self, offset, whence=0):
        CountingFile.seeks.append(offset)
        return super().seek(offset, whence)

    def readBytes(self, count):
        CountingFile.reads.append(count)
        return super().readBytes(count)


@pytest.fixture
def blocks(files, monkeypatch):
    """The server with 4 KiB blocks over the 1 MiB test film, counting Kodi's seeks."""
    import sys

    module, server, video = files
    monkeypatch.setattr(sys.modules["xbmcvfs"], "File", CountingFile, raising=False)
    monkeypatch.setattr(module, "BLOCK", 4096)
    monkeypatch.setattr(module, "SKIP_FORWARD", 4 * 4096)
    monkeypatch.setattr(module, "CACHE_BYTES", 64 * 4096)
    CountingFile.seeks.clear(), CountingFile.reads.clear(), VfsFile.opened.clear()
    server.start("127.0.0.1")
    address, port = server.share(str(video))
    return module, server, video, address, port


def wait_idle(server):
    for _ in range(100):
        if server._idle:
            return
        time.sleep(0.01)


def test_any_range_comes_back_byte_for_byte(blocks):
    _module, server, video, address, port = blocks
    data = video.read_bytes()
    for first, last in [(0, 9), (4095, 4096), (100000, 140000), (0, 9), (1048000, 1048575),
                        (8191, 8191), (500000, 500100), (499990, 500200), (4096 * 3, 4096 * 7 - 1)]:
        status, headers, body = get(port, address, {"Range": "bytes={}-{}".format(first, last)})
        assert status == 206 and body == data[first:last + 1]
        assert headers["Content-Range"] == "bytes {}-{}/{}".format(first, last, len(data))
        wait_idle(server)
    assert get(port, address)[2] == data


def test_ranges_read_before_come_from_memory(blocks):
    """FFmpeg reads the file's start and its index again for every frame: on an https stream
    each of those was a new connection to the CDN (about 1.2 s)."""
    _module, server, _video, address, port = blocks
    for first in (0, 900000):
        get(port, address, {"Range": "bytes={}-{}".format(first, first + 9)})
        wait_idle(server)
    seeks, reads = len(CountingFile.seeks), len(CountingFile.reads)
    for first in (0, 900000, 3, 900005):
        assert get(port, address, {"Range": "bytes={}-{}".format(first, first + 4)})[0] == 206
        wait_idle(server)
    assert len(CountingFile.seeks) == seeks and len(CountingFile.reads) == reads


def test_a_little_ahead_is_read_through_not_sought(blocks):
    _module, server, _video, address, port = blocks
    get(port, address, {"Range": "bytes=0-99"})
    wait_idle(server)
    seeks = len(CountingFile.seeks)
    assert get(port, address, {"Range": "bytes=12288-12297"})[0] == 206  # 2 blocks further on
    wait_idle(server)
    assert len(CountingFile.seeks) == seeks
    assert get(port, address, {"Range": "bytes=600000-600009"})[0] == 206  # far: a seek
    assert CountingFile.seeks[-1] == 600000 // 4096 * 4096


def test_memory_is_bounded_and_dropped_with_the_video(blocks):
    module, server, video, address, port = blocks
    assert get(port, address)[0] == 200  # the whole film: far more than the memory
    wait_idle(server)
    assert server._block_bytes <= module.CACHE_BYTES
    other = video.with_name("other.mkv")
    other.write_bytes(b"z" * 10000)
    second, _port = server.share(str(other))
    assert server._block_bytes == 0 and not server._blocks
    assert get(port, second, {"Range": "bytes=9990-"})[2] == b"z" * 10


def test_a_block_that_cannot_be_reached_mid_range_cuts_the_answer_short(blocks, monkeypatch):
    """Headers already sent: the body stops before its length, so the engine's read fails;
    it never gets bytes from another offset."""
    module, server, video, address, port = blocks
    monkeypatch.setattr(module, "SKIP_FORWARD", 0)
    real_read = module._Reader.read
    calls = []

    def read(self, count):
        calls.append(count)
        if len(calls) == 2:
            self.position = None  # lost track: the next block needs a seek
            return b""
        return real_read(self, count)

    monkeypatch.setattr(module._Reader, "read", read)
    monkeypatch.setattr(CountingFile, "seek", lambda self, *_: -1)
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("GET", address, headers={"Range": "bytes=0-20479"})
    response = connection.getresponse()
    assert response.status == 206
    with pytest.raises(http.client.IncompleteRead):
        response.read()
    connection.close()
    assert video.read_bytes()[40960:45056]  # sanity: the film has those bytes


def test_overlapping_ranges_reuse_kept_handles(blocks):
    """FFmpeg opens the next range before it closes the last: with handles kept for both,
    the second time round nothing is opened again, and a range that goes on from where a
    kept handle stands is read without a seek."""
    import socket

    _module, server, video, address, port = blocks
    data = video.read_bytes()

    def overlapping():
        first = socket.create_connection(("127.0.0.1", port), timeout=5)
        first.sendall("GET {} HTTP/1.1\r\nHost: x\r\nRange: bytes=200000-\r\n\r\n".format(address).encode())
        first.recv(1000)
        status, _headers, body = get(port, address, {"Range": "bytes=700000-700099"})
        first.close()
        assert status == 206 and body == data[700000:700100]

    overlapping()
    for _ in range(100):
        if len(server._idle) == 2:
            break
        time.sleep(0.01)
    opened = len(VfsFile.opened)
    overlapping()
    assert len(VfsFile.opened) == opened


def test_prefetch_keeps_the_first_and_the_last_block(blocks):
    _module, server, video, address, port = blocks
    server.prefetch(str(video))
    assert sorted(index for _path, index in server._blocks) == [0, (1048576 - 1) // 4096]
    seeks = len(CountingFile.seeks)
    get(port, address, {"Range": "bytes=10-99"})
    wait_idle(server)
    get(port, address, {"Range": "bytes=1048000-"})
    assert len(CountingFile.seeks) == seeks  # both from memory
    server.prefetch(str(video.with_name("other.mkv")))  # not the shared video: nothing read
    assert len(CountingFile.seeks) == seeks


@pytest.mark.parametrize("source, warmed", [("file", True), ("screen", False)])
def test_video_file_reads_the_new_video_ahead(controller, kodi, monkeypatch, source, warmed):
    """The header and the index are read into memory in the background soon after the
    picture starts, so the first X-Ray does not wait for them."""
    module, c, files, _sent = controller
    kodi.settings.update(engine_mode="internal", frame_source=source)
    monkeypatch.setattr(module, "active_video_player_id", lambda: 1)
    monkeypatch.setattr(module, "json_rpc", lambda method, params=None: {"item": {"file": "smb://nas/films/Dune.mkv"}})
    monkeypatch.setattr(module.Controller, "WARM_DELAY", 0.0)
    monkeypatch.setattr(c, "_thread", lambda target, name: target())  # at once, here
    opened = []

    class Api:
        def __init__(self, url, token, timeout):
            pass

        def post(self, path, payload):
            opened.append((path, payload))
            return {"opening": True}

    monkeypatch.setattr(module, "XRayApi", Api)
    monkeypatch.setattr(module.ENGINE, "token", "t")
    c.engine_live, c.engine_starting = True, False
    c._warm_video_file()
    assert (("prefetch", "smb://nas/films/Dune.mkv") in files.calls) is warmed
    assert (files.shared == "smb://nas/films/Dune.mkv") is warmed
    # engine 20: the engine opens it ahead too, at the playing position, and keeps it open
    assert opened == ([("/api/v1/video/open", {"video_url": "http://127.0.0.1:40123/token/video",
                                                "position": 61.5})] if warmed else [])
    assert (c.open_video is not None) is warmed


def test_a_video_that_stopped_before_the_read_ahead_is_left_alone(controller, kodi, monkeypatch):
    module, c, files, _sent = controller
    kodi.settings.update(engine_mode="internal", frame_source="file")
    monkeypatch.setattr(module, "active_video_player_id", lambda: 1)
    monkeypatch.setattr(module, "json_rpc", lambda method, params=None: {"item": {"file": "smb://nas/films/Dune.mkv"}})
    waits = []

    def wait(seconds):
        waits.append(seconds)
        c.playback_generation += 1  # stopped (or the next video started) meanwhile
        return False

    monkeypatch.setattr(module.MONITOR, "waitForAbort", wait, raising=False)
    monkeypatch.setattr(c, "_thread", lambda target, name: target())  # at once, here
    c._warm_video_file()
    assert waits == [module.Controller.WARM_DELAY] and not files.calls and files.shared is None


@pytest.mark.parametrize("times, expected", [([None, None], None), ([None, 1.25], 1.25), ([0.0], 0.0)])
def test_missing_time_is_never_the_start_of_the_movie(controller, kodi, monkeypatch, times, expected):
    module, c, files, sent = controller
    kodi.settings.update(engine_mode="external", frame_source="file")
    monkeypatch.setattr(module, "kodi_address", lambda url: "127.0.0.1")
    monkeypatch.setattr(module, "playback_position", lambda: times.pop(0))
    c._request_from_file()
    if expected is None:
        assert not sent and files.shared is None and c.told
    else:
        assert sent[-1][2]["playback"]["position"] == expected


def test_press_before_warmup_also_closes_at_stop(controller, kodi, monkeypatch):
    module, c, files, sent = controller
    kodi.settings.update(frame_source="file", engine_mode="external", linked_key="test", backend_url="http://srv")
    monkeypatch.setattr(module, "kodi_address", lambda _: "127.0.0.1")
    closed = []
    monkeypatch.setattr(c, "_send_close", lambda url, *_: closed.append(url))
    monkeypatch.setattr(c, "_thread", lambda f, name: f())
    c._request_from_file()
    c.stop()
    assert closed == [sent[-1][2]["video_url"]]


@pytest.fixture
def automatic(controller, kodi, monkeypatch):
    module, c, files, sent = controller
    kodi.settings["frame_source"] = "auto"
    monkeypatch.setattr(module, "active_video_player_id", lambda: 1)
    monkeypatch.setattr(c, "_request_scene", module.Controller._request_scene.__get__(c))
    monkeypatch.setattr(c, "_capture_clean", lambda: pytest.fail("unexpected capture"))
    return controller


def failed_capture():
    raise RuntimeError("no capture")


@pytest.mark.parametrize("decoder", ["amc-hevc(S)", "amc-dvhe(S)"])
def test_auto_surface_uses_paused_position_after_failed_capture(automatic, kodi, monkeypatch, decoder):
    module, c, files, sent = automatic
    kodi.true.update(("System.Platform.Android", "VideoPlayer.IsFullscreen"))
    monkeypatch.setattr(c, "_capture_clean", module.Controller._capture_clean.__get__(c))
    monkeypatch.setattr(module.surface, "capture", failed_capture)
    monkeypatch.setattr(module.xbmc, "getInfoLabel",
                        lambda key: decoder if key == "Player.Process(videodecoder)" else "")
    c._warm_video_file()
    c.sync_file_server()
    assert not files.running()
    monkeypatch.setattr(module, "playback_position", lambda: 2490.006)
    c.manual_trigger()
    assert files.shared and len(sent) == 1
    _, endpoint, payload = sent[0]
    assert endpoint == "/api/v1/xray/video" and payload["playback"] == {"position": 2490.006}
    assert "file" not in payload["media"] and "image" not in payload


@pytest.mark.parametrize("android, decoder", [(True, "amc-hevc"), (True, ""), (True, "ff-h264"),
                                               (False, "amc-hevc(S)")])
def test_auto_capture_is_the_probe_before_dock(automatic, kodi, monkeypatch, android, decoder):
    module, c, files, sent = automatic
    if android:
        kodi.true.add("System.Platform.Android")
    monkeypatch.setattr(module.xbmc, "getInfoLabel", lambda key: decoder)
    captures = []

    def capture():
        assert c.overlay is None
        captures.append(True)
        return b"bgra", 1, 1

    monkeypatch.setattr(c, "_capture_clean", capture)
    c._request_scene()
    assert captures == [True] and not files.calls
    assert len(sent) == 1 and sent[0][1] == "/api/v1/xray/frame"


def test_auto_failed_capture_tries_file_once(automatic, monkeypatch):
    module, c, files, sent = automatic
    monkeypatch.setattr(c, "_capture_clean", failed_capture)
    c._request_scene()
    assert files.calls == [("start", "127.0.0.1")]
    assert len(sent) == 1 and sent[0][1] == "/api/v1/xray/video"


@pytest.mark.parametrize("reason", ["live", "missing", "plugin", "time", "old", "share"])
def test_auto_no_usable_file_or_time(automatic, monkeypatch, reason):
    module, c, files, sent = automatic
    monkeypatch.setattr(c, "_capture_clean", failed_capture)
    if reason == "live":
        monkeypatch.setattr(c, "_live_tv", lambda: True)
    elif reason == "missing":
        monkeypatch.setattr(module, "current_media", lambda **kw: None)
    elif reason == "plugin":
        monkeypatch.setattr(module, "current_media", lambda **kw: {"file": "plugin://unresolved"})
    elif reason == "time":
        monkeypatch.setattr(module, "playback_position", lambda: None)
    elif reason == "old":
        monkeypatch.setattr(module, "engine_version_number", lambda: 12)
    else:
        def unavailable(path):
            raise OSError()
        monkeypatch.setattr(files, "share", unavailable)
    c._request_scene()
    assert not sent and files.shared is None and c.told
    assert reason == "share" or not files.running()


@pytest.mark.parametrize("event", ["resume", "seek", "stop", "cancel", "success_after_resume"])
def test_auto_cancel_during_capture_or_time_lookup(automatic, monkeypatch, event):
    module, c, files, sent = automatic

    def capture():
        if event == "success_after_resume":
            c.resume()
            return b"bgra", 1, 1
        if event != "cancel":
            getattr(c, event)()
        failed_capture()

    def cancel():
        c._overlay_closed(c.overlay)
        return 1.0

    monkeypatch.setattr(c, "_capture_clean", capture)
    monkeypatch.setattr(module, "playback_position", cancel)
    c._request_scene()
    assert not sent and not files.running() and c.overlay is None


@pytest.mark.parametrize("source", ["", "screen", "video", "unknown"])
def test_manual_screen_and_old_profiles_never_fall_back(automatic, kodi, monkeypatch, source):
    module, c, files, sent = automatic
    kodi.settings["frame_source"] = source
    kodi.true.add("System.Platform.Android")
    monkeypatch.setattr(module.xbmc, "getInfoLabel", lambda key: "amc-hevc(S)")
    monkeypatch.setattr(c, "_capture_clean", failed_capture)
    c._request_scene()
    assert not sent and not files.running() and c.told


@pytest.mark.parametrize("event", ["pause", "resume", "stop", "seek", "back", "timeout"])
@pytest.mark.parametrize("source", ["auto", "screen"])
def test_late_pause_belongs_to_one_press(automatic, kodi, monkeypatch, event, source):
    module, c, files, sent = automatic
    kodi.settings["frame_source"] = source
    kodi.true.add("VideoPlayer.IsFullscreen")
    kodi.true.discard("Player.Paused")
    monkeypatch.setattr(module, "play_pause", lambda _: None)
    monkeypatch.setattr(c, "_capture_clean", lambda: (b"bgra", 1, 1))
    c.manual_trigger()
    assert not sent and not c.overlay and c.due_at is not None
    c.due_at = 0
    c.tick()
    assert not sent and c.due_at is not None
    if event == "pause":
        kodi.true.add("Player.Paused")
        c.pause()
    elif event == "back":
        kodi.true.discard("VideoPlayer.IsFullscreen")
    elif event == "timeout":
        c._pause_wait = (c.generation, 0)
    else:
        getattr(c, event)()
    if event == "seek":  # a seek only moves the picture: the press starts over there, once
        kodi.true.add("Player.Paused")
    if c.due_at is not None:
        c.due_at = 0
    c.tick()
    c.tick()
    assert len(sent) == int(event in ("pause", "seek"))
    assert c.due_at is None and not c._suppress_pause and not files.running()


@pytest.mark.parametrize("source", ["file", "screen"])
def test_back_during_position_never_reopens_dock(automatic, kodi, monkeypatch, source):
    module, c, files, sent = automatic
    kodi.settings["frame_source"] = source
    monkeypatch.setattr(c, "_capture_clean", lambda: (b"bgra", 1, 1))
    if source == "file":
        c._open_analysing("/api/v1/xray/video")

    def cancel():
        c._overlay_closed(c.overlay)
        return 1.0

    monkeypatch.setattr(module, "playback_position", cancel)
    c._request_scene()
    assert not sent and c.overlay is None and module.HOME.getProperty("XRay.State") != "analyzing"


@pytest.mark.parametrize("stale", [False, True])
def test_failed_file_read_cannot_restart_from_keep_alive(automatic, kodi, monkeypatch, stale):
    module, c, files, sent = automatic
    kodi.settings.update(engine_mode="external", linked_key="example", backend_url="http://example.invalid")
    monkeypatch.setattr(module, "kodi_address", lambda url: "127.0.0.1")
    monkeypatch.setattr(c, "_capture_clean", failed_capture)
    c._request_scene()
    assert c.open_video
    generation = c.generation
    if stale:
        c.generation += 1
        c.playback_generation += 1
        c.open_video = (c.playback_generation, "next", "server", "token")
    c.results.put(("xray", generation, None, module.ApiError("video", status=502)))
    c.tick()
    if stale:
        assert c.open_video[1] == "next"
    else:
        assert c.open_video is None


@pytest.mark.parametrize("source", ["auto", "screen"])
def test_surface_capture_before_dock_on_both_paths(automatic, kodi, monkeypatch, source):
    module, c, files, sent = automatic
    kodi.settings["frame_source"] = source
    kodi.true.update(("System.Platform.Android", "VideoPlayer.IsFullscreen"))
    monkeypatch.setattr(module.xbmc, "getInfoLabel", lambda key: "amc-dvhe(S)")
    monkeypatch.setattr(c, "_capture_clean", module.Controller._capture_clean.__get__(c))
    calls = []
    monkeypatch.setattr(module.surface, "capture", lambda: calls.append(c.overlay) or (b"bgra", 1, 1))
    c._request_scene()
    assert calls == [None] and not files.running() and sent[0][1] == "/api/v1/xray/frame"


def test_learn_from_capture_only_and_ignore_engine_errors(automatic, kodi, monkeypatch):
    module, c, files, sent = automatic
    monkeypatch.setattr(module.xbmc, "getInfoLabel", lambda k: "decoder" if "decoder" in k else "22.0")
    kodi.true.add("VideoPlayer.IsFullscreen")
    module.Preference(c.addon).captured()
    calls = []

    def fail():
        calls.append(1)
        failed_capture()

    monkeypatch.setattr(c, "_capture_clean", fail)
    for index in range(2):
        c.generation += 1
        c._request_scene()
        assert len(calls) == index + 1 and sent[-1][1].endswith("/video")
        assert module.Preference(c.addon).prefers_file == (index == 1)
        if index == 1:
            assert len(c.overlay.notices) == 1 and "redacted debug log" in c.overlay.notices[0]
        c.results.put(("xray", c.generation, None, module.ApiError("server", status=502)))
        c.tick()
        c.close_overlay()
        assert module.Preference(c.addon).prefers_file == (index == 1)
    c.generation += 1
    c._request_scene()
    assert len(calls) == 2 and len(sent) == 3 and sent[-1][1].endswith("/video")
    monkeypatch.setattr(c, "_capture_clean", lambda: (b"bgra", 1, 1))
    c.results.put(("xray", c.generation, None, module.ApiError("read", status=502)))
    c.tick()
    assert len(sent) == 3 and module.Preference(c.addon).prefers_file
    c.close_overlay()
    c.generation += 1
    monkeypatch.setattr(module, "current_media", lambda **kw: {"file": "plugin://unresolved"})
    c._request_scene()
    assert len(sent) == 4 and sent[-1][1].endswith("/frame")
    assert not module.Preference(c.addon).prefers_file


@pytest.mark.parametrize("error", ["Incomplete Surface capture", "Surface capture unavailable"])
def test_surface_errors_never_teach_automatic_but_render_capture_failures_do(automatic, kodi, monkeypatch, error):
    """A black frame, a helper timeout or lost focus fails the Surface helper too: inconclusive."""
    module, c, files, sent = automatic
    state = importlib.import_module("resources.lib.diagnostic_state")
    labels = {"Player.Process(videodecoder)": "amc-hevc(S)", "System.BuildVersion": "22.0"}
    monkeypatch.setattr(module.xbmc, "getInfoLabel", lambda key: labels.get(key, ""))
    kodi.true.update(("System.Platform.Android", "VideoPlayer.IsFullscreen"))
    monkeypatch.setattr(c, "_capture_clean", module.Controller._capture_clean.__get__(c))

    def surface_error():
        raise module.CaptureError(error)

    def render_error(*_):
        raise module.CaptureError("video frame capture failed")

    monkeypatch.setattr(module.surface, "capture", surface_error)
    monkeypatch.setattr(module, "capture_video", render_error)
    module.Preference(c.addon).captured()
    learned = state.read_state("automatic-source.json")

    def press():
        c.close_overlay()
        c.generation += 1
        c._request_scene()
        return sent[-1][1]

    assert [press(), press(), press()] == ["/api/v1/xray/video"] * 3  # answered through Video file
    assert state.read_state("automatic-source.json") == learned and not module.Preference(c.addon).prefers_file
    kodi.true.discard("System.Platform.Android")  # RenderCapture: a real capture failure
    assert [press(), press()] == ["/api/v1/xray/video"] * 2
    assert module.Preference(c.addon).prefers_file


@pytest.mark.parametrize("on_surface, color, sent_color",
                         [(True, "dv_tunnel", "hdr"), (True, "sdr", "sdr"), (False, "dv_tunnel", "dv_tunnel")])
def test_surface_frame_never_sends_dv_tunnel(automatic, kodi, monkeypatch, on_surface, color, sent_color):
    module, c, files, sent = automatic
    kodi.true.add("VideoPlayer.IsFullscreen")
    monkeypatch.setattr(module, "video_color", lambda: color)
    monkeypatch.setattr(module.surface, "active", lambda: on_surface)
    monkeypatch.setattr(c, "_capture_clean", lambda: (b"\0" * 16, 2, 2))
    c._request_scene()
    assert sent[-1][1] == "/api/v1/xray/frame" and sent[-1][2]["color"] == sent_color


@pytest.mark.parametrize("on_surface, aspect, sent_aspect",
                         [(True, 2.39, 2.39), (True, None, None), (False, 2.39, None)])
def test_only_a_surface_frame_sends_the_display_aspect(automatic, kodi, monkeypatch, on_surface, aspect, sent_aspect):
    """Engine 28: the Surface frame is stretched to 1920x1080; the engine draws it back to
    Kodi's display aspect. A RenderCapture frame already has the right shape."""
    module, c, files, sent = automatic
    kodi.true.add("VideoPlayer.IsFullscreen")
    monkeypatch.setattr(module, "display_aspect", lambda: aspect)
    monkeypatch.setattr(module.surface, "active", lambda: on_surface)
    monkeypatch.setattr(c, "_capture_clean", lambda: (b"\0" * 16, 2, 2))
    c._request_scene()
    assert sent[-1][1] == "/api/v1/xray/frame" and sent[-1][2].get("display_aspect") == sent_aspect


def test_auto_preference_tracks_decoder_build_and_prior_success(automatic, monkeypatch):
    module, c, _, _ = automatic
    labels = {"System.BuildVersion": "22", "Player.Process(videodecoder)": "amc-hevc(S)"}
    monkeypatch.setattr(module.xbmc, "getInfoLabel", labels.get)
    monkeypatch.setattr(c.addon, "getAddonInfo", lambda _: "1.3.0")
    pref = lambda: module.Preference(c.addon)
    pref().captured()
    assert not pref().capture_failed()
    pref().captured()
    assert not pref().capture_failed()
    assert pref().capture_failed()
    assert pref().prefers_file
    pref().local_source_unavailable()
    assert not pref().capture_failed() and not pref().capture_failed()
    assert pref().prefers_file
    for key in labels:
        with monkeypatch.context() as patch:
            patch.setitem(labels, key, "changed")
            assert not pref().prefers_file
    monkeypatch.setattr(c.addon, "getAddonInfo", lambda _: "1.3.1")
    assert not pref().prefers_file
