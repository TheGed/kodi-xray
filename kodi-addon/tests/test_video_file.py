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
    kodi.settings.update(frame_source="file", engine_mode="external", api_token="test", backend_url="http://srv")
    monkeypatch.setattr(module, "kodi_address", lambda _: "127.0.0.1")
    closed = []
    monkeypatch.setattr(c, "_send_close", lambda url, *_: closed.append(url))
    monkeypatch.setattr(c, "_thread", lambda f, name: f())
    c._request_from_file()
    c.stop()
    assert closed == [sent[-1][2]["video_url"]]
