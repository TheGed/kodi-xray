"""Picture source: Video file (engine-v13). The add-on serves the playing video over HTTP
with Range requests; the engine reads one frame at the paused position from it."""
import http.server
import threading

import numpy as np
import pytest

from xray.api.schemas import VideoXRayRequest
from xray.media import stream as stream_module
from xray.media.stream import VideoReadError, check_video_url, decoded_color, frame_from_url

from test_screen import AUTH, build, client, seed_actor  # noqa: F401  (fixtures and helpers)

FPS = 10


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    """8 s at 10 fps; frame n is filled with grey level 20 + 2n, so a frame tells its time."""
    import cv2

    path = tmp_path_factory.mktemp("video") / "film.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), FPS, (320, 240))
    for n in range(8 * FPS):
        writer.write(np.full((240, 320, 3), 20 + 2 * n, dtype=np.uint8))
    writer.release()
    return path


@pytest.fixture()
def served(video):
    """The add-on's file server in miniature: GET with Range, the whole rest of the file."""
    data = video.read_bytes()
    seen = {"requests": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_GET(self):
            seen["requests"] += 1
            if self.path != "/token/video":
                self.send_error(404)
                return
            start = 0
            if (self.headers.get("Range") or "").startswith("bytes="):
                start = int(self.headers["Range"][6:].split("-")[0] or 0)
                self.send_response(206)
                self.send_header("Content-Range", "bytes {}-{}/{}".format(start, len(data) - 1, len(data)))
            else:
                self.send_response(200)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(data) - start))
            self.end_headers()
            try:
                self.wfile.write(data[start:])
            except OSError:
                pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:{}/token/video".format(server.server_address[1]), seen
    server.shutdown()
    server.server_close()


def level(frame):
    return float(frame.mean())


READERS = [stream_module._frame_with_opencv, stream_module._frame_with_pyav]


@pytest.mark.parametrize("read", READERS, ids=["opencv", "pyav"])
def test_frame_at_the_paused_position(served, read):
    url, _seen = served
    for seconds in (0.0, 2.0, 5.5):
        frame = read(url, seconds)
        assert frame.shape == (240, 320, 3)
        assert abs(level(frame) - (20 + 2 * round(seconds * FPS))) < 3  # the right frame


@pytest.mark.parametrize("seconds,shown", [(5.5, 55), (5.501, 55), (5.54, 55), (5.599, 55), (5.6, 56), (0.05, 0)])
def test_pyav_reads_the_frame_on_screen_at_that_moment(served, seconds, shown):
    """The frame shown at a moment is the last one stamped at or before it (Kodi rounds the
    position to whole milliseconds), never the next one."""
    url, _seen = served
    assert abs(level(stream_module._frame_with_pyav(url, seconds)) - (20 + 2 * shown)) < 3


def test_pyav_is_used_when_installed(served, monkeypatch):
    url, _seen = served
    used = []
    monkeypatch.setattr(stream_module, "_frame_with_pyav", lambda *a: used.append(a) or np.zeros((2, 2, 3), np.uint8))
    frame_from_url(url, 1.0)
    assert used == [(url, 1.0)]


def test_without_pyav_opencv_reads_the_frame(served, monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_av(name, *args, **kwargs):
        if name == "av":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_av)
    url, _seen = served
    assert abs(level(frame_from_url(url, 2.0)) - 60) < 3


def test_pyav_unreadable_video_is_a_read_error(served):
    url, _seen = served
    with pytest.raises(VideoReadError):
        stream_module._frame_with_pyav(url.replace("/token/", "/other/"), 1.0)


def test_unreadable_video_is_a_read_error(served):
    url, _seen = served
    with pytest.raises(VideoReadError):
        frame_from_url(url.replace("/token/", "/other/"), 1.0)


@pytest.mark.parametrize("url", [
    "https://192.168.1.10:8790/x", "http://kodi.local:8790/x", "http://8.8.8.8:8790/x",
    "http://192.168.1.10/x", "http://u:p@192.168.1.10:8790/x", "http://192.168.1.10:8790/x?y=1",
    "file:///etc/passwd",
])
def test_only_the_home_network_over_plain_http(url):
    with pytest.raises(ValueError):
        check_video_url(url)


@pytest.mark.parametrize("url", ["http://192.168.1.10:8790/a/video", "http://127.0.0.1:40000/a/video",
                                 "http://10.0.0.5:1/v", "http://[fe80::1]:8790/v",
                                 "http://100.87.73.69:8790/v"])  # Tailscale
def test_home_network_addresses_are_fine(url):
    assert check_video_url(url) == url


def test_colour_handling_of_decoded_frames():
    image = np.random.default_rng(1).integers(0, 255, (60, 80, 3), dtype=np.uint8)
    assert np.array_equal(decoded_color(image, "sdr"), image)
    dv = decoded_color(image, "dv_tunnel")
    assert dv.shape == image.shape and np.array_equal(dv[:, :, 0], dv[:, :, 1])  # brightness only
    assert decoded_color(image, "hdr").shape == image.shape


def request(url, position=2.0):
    return VideoXRayRequest.model_validate({
        "client_id": "cb1",
        "media": {"media_type": "movie", "unique_ids": {"tmdb": "238"}},
        "playback": {"position": position},
        "video_url": url,
    })


def test_analyze_video_reads_once_then_uses_the_cache(tmp_path, served):
    url, seen = served
    _settings, database, analyzer = build(tmp_path)
    media_id, _ = analyzer.register_screen_media(request(url).media)
    seed_actor(database, media_id)
    first = analyzer.analyze_video(request(url))
    assert first["source"] == "file" and first["cache_hit"] is False
    assert first["frame"] == {"width": 320, "height": 240}
    reads = seen["requests"]
    again = analyzer.analyze_video(request(url))
    assert again["cache_hit"] is True and again["source"] == "file"
    assert seen["requests"] == reads  # nothing read from Kodi for a cached moment


def test_video_endpoint(client, served):
    http_client, _svc = client
    url, _seen = served
    body = request(url).model_dump()
    answer = http_client.post("/api/v1/xray/video", headers=AUTH, json=body)
    assert answer.status_code == 200, answer.text
    assert answer.json()["source"] == "file"
    body["video_url"] = url.replace("/token/", "/gone/")
    body["playback"]["position"] = 4.0  # not cached
    assert http_client.post("/api/v1/xray/video", headers=AUTH, json=body).status_code == 502
    body["video_url"] = "http://8.8.8.8:80/x"
    refused = http_client.post("/api/v1/xray/video", headers=AUTH, json=body)
    assert refused.status_code == 422 and "8.8.8.8" not in refused.text
    assert http_client.post("/api/v1/xray/video", json=body).status_code == 401
    health = http_client.get("/api/v1/health").json()
    assert health["checks"]["video_file"] is True


def test_switching_the_picture_source_reads_the_frame_again(tmp_path, served):
    """Review #10: a screen capture and a file decode at the same moment shared one cache entry:
    Video file (chosen to correct a poor capture) got the capture's faces, labelled "file"."""
    import base64

    from test_screen import frame_request, png

    url, seen = served
    _settings, database, analyzer = build(tmp_path)
    media_id, _ = analyzer.register_screen_media(request(url).media)
    seed_actor(database, media_id)
    screen = frame_request()
    screen.playback.position = 2.0
    analyzer.analyze_frame(screen, base64.b64decode(screen.image) if screen.image else png())
    reads = seen["requests"]
    from_file = analyzer.analyze_video(request(url))
    assert from_file["cache_hit"] is False and seen["requests"] > reads
    assert from_file["frame"] == {"width": 320, "height": 240}
    hdr = request(url)
    hdr.color = "hdr"  # another colour handling is another picture
    assert analyzer.analyze_video(hdr)["cache_hit"] is False
    assert analyzer.analyze_video(request(url))["cache_hit"] is True


class Capture:
    """cv2.VideoCapture whose seek did not happen: it reads on from the start."""
    def __init__(self, set_ok, pos_ms):
        self.set_ok, self.pos_ms = set_ok, pos_ms

    def isOpened(self):
        return True

    def set(self, *_):
        return self.set_ok

    def read(self):
        return True, np.zeros((24, 32, 3), np.uint8)

    def get(self, _prop):
        return self.pos_ms

    def release(self):
        pass


@pytest.mark.parametrize("set_ok,pos_ms", [(False, 2_550_000.0), (True, 40.0)])
def test_a_failed_seek_is_a_read_error_not_the_wrong_frame(monkeypatch, set_ok, pos_ms):
    """Review #11: VideoCapture.set's answer was ignored; a source that can't seek gave the
    film's first frame for 42:30, and that was analysed and cached as 42:30."""
    import cv2

    monkeypatch.setattr(cv2, "VideoCapture", lambda *_a: Capture(set_ok, pos_ms))
    with pytest.raises(VideoReadError):
        stream_module._frame_with_opencv("http://127.0.0.1:1/token/video", 2550.0)


def test_a_seek_that_lands_near_the_position_is_fine(monkeypatch):
    import cv2

    monkeypatch.setattr(cv2, "VideoCapture", lambda *_a: Capture(True, 2_548_000.0))
    assert stream_module._frame_with_opencv("http://127.0.0.1:1/token/video", 2550.0).shape == (24, 32, 3)


def test_answers_saved_before_engine_18_are_never_served():
    """The dock's crew photos were saved as faces by add-on 1.0.7 to 1.0.7.3 (CB1): engine 18
    keys its saved answers anew, so every older one is a miss."""
    from xray.recognition import analyzer

    assert analyzer.ANALYZER_VERSION == "7"


class _FakeFrame:
    def __init__(self, pts):
        self.pts = pts

    def to_ndarray(self, format):
        return np.zeros((24, 32, 3), np.uint8)


class _FakePacket:
    def __init__(self, pts, context, log):
        self.pts, self.context, self.log = pts, context, log

    def decode(self):
        self.log.append((self.pts, getattr(self.context, "skip_frame", "DEFAULT")))
        return [_FakeFrame(self.pts)]


class _FakeContainer:
    """A container whose seek is ignored: decoding starts at the film's first frame. One
    frame per packet, 10 per second; `pts` lists them (default: `count` from `first_pts`)."""
    def __init__(self, first_pts=0, count=50, pts=None):
        from fractions import Fraction

        self.pts = list(pts) if pts is not None else [first_pts + n for n in range(count)]
        self.log = []
        stream = type("S", (), {})()
        stream.time_base, stream.start_time = Fraction(1, 10), 0
        stream.codec_context = type("C", (), {})()
        self.streams = type("Streams", (), {"video": [stream]})()

    def seek(self, *_a, **_k):
        pass

    def demux(self, stream):
        return (_FakePacket(p, stream.codec_context, self.log) for p in self.pts)

    def close(self):
        pass


def test_pyav_a_failed_seek_is_a_read_error_not_the_wrong_frame(monkeypatch):
    import av

    monkeypatch.setattr(av, "open", lambda *_a, **_k: _FakeContainer())
    with pytest.raises(VideoReadError):
        stream_module._frame_with_pyav("http://127.0.0.1:1/token/video", 2550.0)


def test_pyav_never_decodes_without_end(monkeypatch):
    import av

    monkeypatch.setattr(av, "open", lambda *_a, **_k: _FakeContainer(first_pts=0, count=10_000))
    monkeypatch.setattr(stream_module, "SEEK_SLACK_SEC", 10_000.0)
    with pytest.raises(VideoReadError):
        stream_module._frame_with_pyav("http://127.0.0.1:1/token/video", 900.0)


def test_pyav_skips_only_frames_well_before_the_position(monkeypatch):
    """Frames no other frame refers to are skipped up to a quarter second before the
    position; from there every frame is decoded."""
    import av

    container = _FakeContainer(count=100)
    monkeypatch.setattr(av, "open", lambda *_a, **_k: container)
    stream_module._frame_with_pyav("http://127.0.0.1:1/token/video", 5.0)
    modes = dict(container.log)
    assert all(modes[p] == "NONREF" for p in range(0, 48))  # before 4.75 s
    assert all(modes[p] == "DEFAULT" for p in range(48, 51))  # 4.8 s to the frame past 5.0 s
    assert max(modes) == 51  # stopped at the first frame after the position


def test_pyav_a_gap_in_the_video_is_read_again_without_skipping(monkeypatch):
    """The last frame before the position lies where frames were skipped (a gap in the
    video): a skipped frame could have been on screen, so it is read again in full."""
    import av

    opened = []

    def open_(*_a, **_k):
        opened.append(_FakeContainer(pts=list(range(0, 50)) + list(range(100, 120))))
        return opened[-1]

    monkeypatch.setattr(av, "open", open_)
    stream_module._frame_with_pyav("http://127.0.0.1:1/token/video", 9.0)
    assert len(opened) == 2
    assert {mode for _pts, mode in opened[1].log} == {"DEFAULT"}


@pytest.mark.parametrize("codec", ["libx264", "libx265"])
def test_pyav_skipping_gives_the_very_frame_a_full_decode_gives(tmp_path, codec):
    """B-frames, a pyramid of references and a long keyframe interval, like a 4K WEB-DL:
    the frame read with skipping is identical, byte for byte, to the one a full decode gives."""
    av = pytest.importorskip("av")
    path = str(tmp_path / "gop.mkv")
    rng = np.random.default_rng(3)
    base = rng.integers(0, 255, (96, 160, 3), dtype=np.uint8)
    with av.open(path, "w") as out:
        video = out.add_stream(codec, rate=24)
        video.width, video.height, video.pix_fmt = 160, 96, "yuv420p"
        if codec == "libx264":
            video.options = {"bf": "3", "b_strategy": "0", "g": "96", "x264-params": "b-pyramid=normal:keyint=96:scenecut=0"}
        else:
            video.options = {"x265-params": "bframes=4:b-pyramid=1:keyint=96:min-keyint=96:scenecut=0:log-level=error"}
        for n in range(96):
            picture = np.roll(base, n * 3, axis=1).copy()
            picture[:, :, 0] = (picture[:, :, 0].astype(int) + n * 2) % 255
            frame = av.VideoFrame.from_ndarray(picture, format="rgb24")
            for packet in video.encode(frame):
                out.mux(packet)
        for packet in video.encode():
            out.mux(packet)
    for seconds in (0.9, 1.5, 2.0, 2.7, 3.3, 3.9):
        skipped = stream_module._read_with_pyav(path, seconds, skip_nonref=True)
        full = stream_module._read_with_pyav(path, seconds, skip_nonref=False)
        assert np.array_equal(skipped, full)
