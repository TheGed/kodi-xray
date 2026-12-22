"""Picture source: Video file (engine-v13). The add-on serves the playing video over HTTP
with Range requests; the engine reads one frame at the paused position from it."""
import http.server
import threading
import time

import numpy as np
import pytest

from xray.api.schemas import VideoXRayRequest
from xray.media import stream as stream_module
from xray.media.stream import VideoReadError, check_video_url, decoded_color, frame_from_url

from test_screen import AUTH, build, client, seed_actor  # noqa: F401  (fixtures and helpers)

FPS = 10


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    """8 s at 10 fps; frame n is filled with grey level 20 + 2n, so a frame tells its time.
    Written with the development PyAV (the engine's own FFmpeg has no encoders)."""
    import av

    path = tmp_path_factory.mktemp("video") / "film.avi"
    with av.open(str(path), "w") as container:
        stream = container.add_stream("mjpeg", rate=FPS)
        stream.width, stream.height, stream.pix_fmt = 320, 240, "yuvj420p"
        for n in range(8 * FPS):
            frame = av.VideoFrame.from_ndarray(np.full((240, 320, 3), 20 + 2 * n, dtype=np.uint8), format="bgr24")
            frame.pts = n
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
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


def test_frame_at_the_paused_position(served):
    url, _seen = served
    for seconds in (0.0, 2.0, 5.5):
        frame = frame_from_url(url, seconds)
        assert frame.shape == (240, 320, 3)
        assert abs(level(frame) - (20 + 2 * round(seconds * FPS))) < 3  # the right frame


@pytest.mark.parametrize("seconds,shown", [(5.5, 55), (5.501, 55), (5.54, 55), (5.599, 55), (5.6, 56), (0.05, 0)])
def test_pyav_reads_the_frame_on_screen_at_that_moment(served, seconds, shown):
    """The frame shown at a moment is the last one stamped at or before it (Kodi rounds the
    position to whole milliseconds), never the next one."""
    url, _seen = served
    assert abs(level(stream_module._frame_with_pyav(url, seconds)) - (20 + 2 * shown)) < 3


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
    "http://[::ffff:8.8.8.8]:8790/v", "http://0.0.0.0:8790/v", "http://[::]:8790/v",
    "http://224.0.0.1:8790/v", "http://[ff02::1]:8790/v", "http://192.0.2.10:8790/v",
])
def test_only_the_home_network_over_plain_http(url):
    with pytest.raises(ValueError):
        check_video_url(url)


@pytest.mark.parametrize("url", ["http://192.168.1.10:8790/a/video", "http://127.0.0.1:40000/a/video",
                                 "http://10.0.0.5:1/v", "http://[fe80::1]:8790/v",
                                 "http://[fd7a:115c:a1e0::1]:8790/v",
                                 "http://100.87.73.69:8790/v", "http://[::ffff:100.87.73.69]:8790/v",
                                 "http://[::ffff:192.168.1.10]:8790/v", "http://[::1]:8790/v"])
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


def test_video_cache_follows_the_shared_video_but_cast_follows_the_title(tmp_path, monkeypatch):
    """Older add-ons already give each playing source a fresh file server address."""
    _, db, analyzer = build(tmp_path)
    one = request("http://127.0.0.1:8765/first/video", 3.9)
    two = request("http://127.0.0.1:8765/second/video", 3.9)
    media, key = analyzer.register_screen_media(one.media)
    seed_actor(db, media)
    reads = []

    def read(url, position):
        reads.append((url, position))
        return np.full((240, 320, 3), 0 if url == one.video_url else 255, np.uint8)

    monkeypatch.setattr(stream_module, "frame_from_url", read)
    detect = analyzer.recognizer.detect
    monkeypatch.setattr(analyzer.recognizer, "detect",
                        lambda image, *args, **kw: detect(image, *args, **kw) if image.mean() < 100 else [])
    for source in (one, two, one):
        first = analyzer.analyze_video(source)
        repeat = analyzer.analyze_video(source)
        assert not first["cache_hit"] and repeat["cache_hit"]
        assert first["media_key"] == repeat["media_key"] == key
        assert first["gallery_ready"] == repeat["gallery_ready"] == 1
        assert bool(first["people"]) == (source is one)
        assert repeat["people"] == first["people"]
    assert reads == [(r.video_url, 3.9) for r in (one, two, one)]
    with db.connect() as conn:
        for table in ("media", "embeddings", "analyses", "detections"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1


def test_legacy_video_cache_without_a_source_is_replaced_privately(tmp_path, monkeypatch, caplog):
    import json
    import logging

    caplog.set_level(logging.INFO)
    _, db, analyzer = build(tmp_path)
    secret = "private-share-for-this-playback"
    video = request(f"http://127.0.0.1:8765/{secret}/video")
    media, key = analyzer.register_screen_media(video.media)
    seed_actor(db, media)
    bucket = round(video.playback.position / analyzer.settings.analysis.cache_window_sec)
    db.put_analysis(media, video.playback.position, bucket, analyzer._picture_cache_id("file", "sdr"),
                    {"timestamp": video.playback.position, "people": [], "media_key": key}, 10.0)
    monkeypatch.setattr(stream_module, "frame_from_url", lambda *_: np.zeros((240, 320, 3), np.uint8))
    fresh = analyzer.analyze_video(video)
    cached = analyzer.analyze_video(video)
    assert fresh["people"] and not fresh["cache_hit"]
    assert cached["people"] == fresh["people"] and cached["cache_hit"]
    _, _, restarted = build(tmp_path)
    after_restart = restarted.analyze_video(video)
    assert not after_restart["cache_hit"] and after_restart["people"] == fresh["people"]
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM analyses").fetchone()[0] == 1
        dump = "\n".join(conn.iterdump())
    for content in (dump, caplog.text, json.dumps([fresh, cached, after_restart])):
        assert secret not in content and "127.0.0.1:8765" not in content
    assert "_video_share" not in fresh and "_video_share" not in cached


def test_video_endpoint(client, served):
    http_client, _svc = client
    url, _seen = served
    body = request(url).model_dump()
    answer = http_client.post("/api/v1/xray/video", headers=AUTH, json=body)
    assert answer.status_code == 200, answer.text
    assert answer.json()["source"] == "file"
    # Legacy wire format, no new source ID. The same timestamp on another
    # share must fail if unreadable, even though this one is cached.
    assert http_client.post("/api/v1/xray/video", headers=AUTH, json=body).json()["cache_hit"]
    body["video_url"] = url.replace("/token/", "/gone/")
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


def test_answers_saved_before_silent_eof_fix_are_never_served():
    """Previously cached answers could contain a frame from before a silent EOF."""
    from xray.recognition import analyzer

    assert int(analyzer.ANALYZER_VERSION) >= 8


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


# -- engine 20: no wrong frame after a decode error; the video kept open while it plays -------

class _FailingContainer(_FakeContainer):
    """Decodes a few frames after the keyframe, then FFmpeg fails (a dropped connection)."""
    def __init__(self, fail_after, **kwargs):
        super().__init__(**kwargs)
        self.fail_after = fail_after

    def demux(self, stream):
        import av

        for n, packet in enumerate(super().demux(stream)):
            if n == self.fail_after:
                raise av.error.InvalidDataError(1094995529, "Invalid data found when processing input")
            yield packet


def test_pyav_an_error_after_some_frames_is_a_read_error_not_an_earlier_frame(monkeypatch):
    """Frames 0-2 decoded, then FFmpeg fails before the frame at 4.0 s: frame 0.2 s is not the
    frame on screen at 4.0 s, so nothing is answered (engine 19 answered with it)."""
    import av

    monkeypatch.setattr(av, "open", lambda *_a, **_k: _FailingContainer(3, count=60))
    with pytest.raises(VideoReadError):
        stream_module._frame_with_pyav("http://127.0.0.1:1/token/video", 4.0)
    stream_module.close_video()
    monkeypatch.setattr(av, "open", lambda *_a, **_k: _FailingContainer(3, count=60))
    with pytest.raises(VideoReadError):
        frame_from_url("http://127.0.0.1:1/token/video", 4.0)
    assert stream_module._KEPT.count() == 0  # a failed video is never kept


def test_kept_video_gives_the_very_frames_a_fresh_open_gives(tmp_path):
    """Read in any order from one open video, every frame is byte for byte the one a video
    opened for that read alone gives (PyAV's seek empties the decoder)."""
    av = pytest.importorskip("av")
    path = str(tmp_path / "gop.mkv")
    rng = np.random.default_rng(5)
    base = rng.integers(0, 255, (96, 160, 3), dtype=np.uint8)
    with av.open(path, "w") as out:
        video = out.add_stream("libx264", rate=24)
        video.width, video.height, video.pix_fmt = 160, 96, "yuv420p"
        video.options = {"bf": "3", "b_strategy": "0", "g": "48", "x264-params": "b-pyramid=normal:keyint=48:scenecut=0"}
        for n in range(144):
            picture = np.roll(base, n * 3, axis=1).copy()
            picture[:, :, 0] = (picture[:, :, 0].astype(int) + n * 2) % 255
            for packet in video.encode(av.VideoFrame.from_ndarray(picture, format="rgb24")):
                out.mux(packet)
        for packet in video.encode():
            out.mux(packet)
    kept = stream_module._Video(path)
    try:
        for seconds in (4.5, 0.9, 5.9, 2.0, 2.0, 0.0, 3.3, 1.5, 5.0):
            again = stream_module._read_kept(kept, seconds, {})
            fresh = stream_module._frame_with_pyav(path, seconds)
            assert np.array_equal(again, fresh), seconds
    finally:
        kept.close()


def test_the_video_stays_open_between_presses_and_closes_at_the_end(served, monkeypatch):
    import av

    url, _seen = served
    opens = []
    real_open = av.open
    monkeypatch.setattr(av, "open", lambda *a, **k: opens.append(1) or real_open(*a, **k))
    stream_module.close_video()
    assert stream_module.open_video(url, 2.0) is True
    for seconds in (2.0, 5.5, 0.0):
        frame = frame_from_url(url, seconds)
        assert abs(level(frame) - (20 + 2 * round(seconds * FPS))) < 3
    assert len(opens) == 1
    assert stream_module.close_video(url) == 1
    assert stream_module._KEPT.count() == 0
    frame_from_url(url, 1.0)
    assert len(opens) == 2


def test_a_press_long_after_the_last_one_still_seeks(monkeypatch):
    """PyAV's read timeout went on running after a read: past it, FFmpeg gave up the next seek at
    once and read the film from where it stood (11 GB, 2026-12-22)."""
    import importlib.util
    from pathlib import Path

    import cv2

    path = Path(__file__).parents[2] / "infra" / "engine" / "smoke_test.py"
    spec = importlib.util.spec_from_file_location("smoke_test", path)
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    noise = np.random.default_rng(1).integers(0, 255, (480, 640, 3), dtype=np.uint8)
    jpeg = cv2.imencode(".jpg", noise)[1].tobytes()
    film = smoke.mjpeg_avi(jpeg, frames=120, fps=10)
    starts = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            start = int((self.headers.get("Range") or "bytes=0-")[6:].split("-")[0])
            starts.append(start)
            self.send_response(206)
            self.send_header("Content-Range", "bytes {}-{}/{}".format(start, len(film) - 1, len(film)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(film) - start))
            self.end_headers()
            try:
                self.wfile.write(film[start:])
            except OSError:
                pass

    monkeypatch.setattr(stream_module, "READ_TIMEOUT_MS", 500)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:{}/film".format(server.server_address[1])
    try:
        frame_from_url(url, 0.5)
        before = len(starts)
        time.sleep(0.8)
        frame_from_url(url, 10.0)
        assert starts[before:] and starts[before] > len(film) * 0.75  # straight to the tenth second
    finally:
        stream_module.close_video(url)
        server.shutdown()
        server.server_close()


def test_a_kept_video_that_fails_is_opened_once_more(monkeypatch):
    """The open video's connection to Kodi went stale: it is opened again once, not an error."""
    import av

    containers = [_FailingContainer(0, count=60), _FakeContainer(count=60)]
    monkeypatch.setattr(av, "open", lambda *_a, **_k: containers.pop(0))
    stream_module.close_video()
    url = "http://127.0.0.1:1/token/video"
    stream_module._KEPT.take(url)  # opened ahead: the failing one
    frame_from_url(url, 4.0)
    assert containers == []
    stream_module.close_video()


def test_no_more_videos_open_than_the_limit(monkeypatch):
    import av

    monkeypatch.setattr(av, "open", lambda *_a, **_k: _FakeContainer(count=60))
    stream_module.close_video()
    stream_module.configure(max_open_videos=2, max_parallel_reads=1)
    try:
        for n in range(4):
            frame_from_url("http://127.0.0.1:1/token{}/video".format(n), 1.0)
        assert stream_module._KEPT.count() == 2
    finally:
        stream_module.configure(max_open_videos=2, max_parallel_reads=2)
        stream_module.close_video()


def test_different_frames_in_one_cache_window_are_not_interchangeable(tmp_path, served):
    url, _ = served
    _, db, analyzer = build(tmp_path)
    media, _ = analyzer.register_screen_media(request(url).media)
    seed_actor(db, media)
    for position, hit in [(2.0, False), (2.2, False), (2.2, True), (2.0, False)]:
        answer = analyzer.analyze_video(request(url, position))
        assert answer["timestamp"] == position and answer["cache_hit"] is hit


def test_silent_eof_cannot_substitute_an_earlier_frame(tmp_path):
    import av

    path = tmp_path / "clip.mp4"
    with av.open(str(path), "w", options={"movflags": "+faststart"}) as mux:
        video = mux.add_stream("libx264", rate=25)
        video.width, video.height, video.pix_fmt = 160, 120, "yuv420p"
        video.options = {"g": "100", "bf": "0", "sc_threshold": "0"}
        for n in range(200):
            frame = av.VideoFrame.from_ndarray(np.full((120, 160, 3), 20 + n, np.uint8), format="bgr24")
            frame.pts = n
            for packet in video.encode(frame):
                mux.mux(packet)
        for packet in video.encode():
            mux.mux(packet)
    with av.open(str(path)) as source:
        end = [pkt.pos for pkt in source.demux(video=0) if pkt.size][135]
    assert stream_module._frame_with_pyav(str(path), 7.99).size
    short = tmp_path / "short.mp4"
    short.write_bytes(path.read_bytes()[:end])  # header still reports 8 s, data ends at 5.4 s
    with pytest.raises(VideoReadError):
        stream_module._frame_with_pyav(str(short), 6.5)


def test_keep_alive_refreshes_the_idle_clock(monkeypatch):
    import av
    from types import SimpleNamespace

    s = stream_module
    now = [0.0]
    url = "http://127.0.0.1:1/active/video"
    monkeypatch.setattr(s, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(av, "open", lambda *a, **kw: _FakeContainer())
    pool = s._KeptVideos()
    monkeypatch.setattr(s, "_KEPT", pool)
    monkeypatch.setattr(pool, "_start_reaper", lambda: None)
    for now[0] in range(0, 901, 45):
        assert s.open_video(url)
        pool.expire(now[0])
        assert pool.count() == 1
    pool.expire(now[0] + 601)
    assert pool.count() == 0


@pytest.mark.parametrize("stop", [False, True])
def test_press_shares_inflight_open_and_stop_cancels_it(monkeypatch, stop):
    import av
    from concurrent.futures import ThreadPoolExecutor

    s = stream_module
    url = "http://127.0.0.1:1/warming/video"
    pool = s._KeptVideos()
    monkeypatch.setattr(s, "_KEPT", pool)
    started, release, closed = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def slow(*args, **kwargs):
        calls.append(True)
        started.set()
        assert release.wait(3)
        container = _FakeContainer()
        container.close = closed.set
        return container

    monkeypatch.setattr(av, "open", slow)
    assert s.open_video(url, background=True)
    assert started.wait(2)
    joined = threading.Event()
    reserve = pool.reserve

    def observe(*args, **kwargs):
        pending, owner = reserve(*args, **kwargs)
        if not owner:
            joined.set()
        return pending, owner

    monkeypatch.setattr(pool, "reserve", observe)
    with ThreadPoolExecutor(1) as worker:
        press = worker.submit(s.frame_from_url, url, 2)
        assert joined.wait(2)
        if stop:
            assert s.close_video(url) == 1
        release.set()
        if stop:
            with pytest.raises(VideoReadError):
                press.result(timeout=2)
            assert closed.wait(2) and pool.count() == 0
        else:
            assert press.result(timeout=2).size
            assert s.close_video(url) == 1 and closed.wait(2)
    assert len(calls) == 1


def test_missing_screen_time_neither_reads_nor_writes_the_first_frame_cache(tmp_path):
    from test_screen import frame_request, png

    _, database, analyzer = build(tmp_path)
    screen = frame_request()
    media_id, _ = analyzer.register_screen_media(screen.media)
    seed_actor(database, media_id)
    screen.playback.position = 0.0
    for cache, hit in [(False, False), (True, False), (False, False), (True, True)]:
        screen.use_cache = cache
        assert analyzer.analyze_frame(screen, png())["cache_hit"] is hit


def test_no_video_track_releases_container(monkeypatch):
    import av

    closed = []
    container = _FakeContainer()
    container.streams.video = []
    container.close = lambda: closed.append(True)
    monkeypatch.setattr(av, "open", lambda *a, **kw: container)
    with pytest.raises(VideoReadError):
        stream_module._Video("audio-only")
    assert closed == [True]


def test_stop_between_seek_failure_and_retry_prevents_reopen(monkeypatch):
    import av

    pool = stream_module._KeptVideos()
    url = "video"
    calls = []
    monkeypatch.setattr(av, "open", lambda *a, **kw: calls.append(True) or _FakeContainer())
    video, _ = pool.take(url)
    close = pool._later_close

    def stop(old):
        close(old)
        assert pool.forget(url)

    monkeypatch.setattr(pool, "_later_close", stop)
    with pytest.raises(VideoReadError):
        pool.replace(url, video, {})
    assert calls == [True] and pool.count() == 0


# -- engine 28: MPEG-TS seeks that land after the position; Kodi's time origin ----------------

MARKER_FPS, MARKER_FRAMES, MARKER_BITS = 25, 200, 8


def _marker_picture(n):
    """Frame n carries n in binary as eight black/white bars: every frame boundary is a hard cut."""
    picture = np.zeros((64, 16 * MARKER_BITS, 3), np.uint8)
    for bit in range(MARKER_BITS):
        picture[:, bit * 16:(bit + 1) * 16] = 230 if (n >> bit) & 1 else 25
    return picture


def _marker_index(image):
    grey = image.mean(axis=2)
    return sum(1 << bit for bit in range(MARKER_BITS) if grey[8:-8, bit * 16 + 4:(bit + 1) * 16 - 4].mean() > 128)


def _marker_video(path, fmt, bframes, video_start_frames=0, audio=False):
    """200 frames at 25 fps (x264, keyframe every 2 s), the video starting `video_start_frames`
    after the file's zero; with `audio`, a silent track from zero (audio before the video)."""
    from fractions import Fraction

    av = pytest.importorskip("av")
    try:
        av.codec.Codec("libx264", "w")
    except Exception:
        pytest.skip("this PyAV has no libx264 encoder")
    with av.open(str(path), "w", format=fmt) as out:
        video = out.add_stream("libx264", rate=MARKER_FPS)
        video.width, video.height, video.pix_fmt = 16 * MARKER_BITS, 64, "yuv420p"
        video.options = {"bf": str(bframes), "g": "50", "x264-params": "keyint=50:scenecut=0"}
        sound, samples = None, 0
        if audio:
            sound = out.add_stream("aac" if fmt == "mp4" else "mp2", rate=48000)
            sound.layout = "mono"
        for n in range(MARKER_FRAMES):
            while sound is not None and samples / 48000 <= (n + video_start_frames) / MARKER_FPS:
                chunk = av.AudioFrame.from_ndarray(np.zeros((1, 1024 if fmt == "mp4" else 1152), np.int16),
                                                   format="s16", layout="mono")
                chunk.sample_rate, chunk.pts = 48000, samples
                samples += chunk.samples
                for packet in sound.encode(chunk):
                    out.mux(packet)
            frame = av.VideoFrame.from_ndarray(_marker_picture(n), format="rgb24")
            frame.pts, frame.time_base = n + video_start_frames, Fraction(1, MARKER_FPS)
            for packet in video.encode(frame):
                out.mux(packet)
        for packet in video.encode():
            out.mux(packet)
        if sound is not None:
            for packet in sound.encode():
                out.mux(packet)
    with av.open(str(path)) as source:
        stream = source.streams.video[0]
        # Kodi counts from the container's start: where the first video frame is in Kodi time.
        return float(stream.start_time * stream.time_base) - source.start_time / 1_000_000


MARKER_CASES = {
    "ts-bframes": ("mpegts", 2, 0, False),
    "ts-no-bframes": ("mpegts", 0, 0, False),
    "ts-late-start": ("mpegts", 2, 250, False),  # the video's timestamps start at 10 s
    "ts-audio-first": ("mpegts", 2, 12, True),
    "mp4": ("mp4", 2, 0, False),
    "mp4-audio-first": ("mp4", 2, 12, True),  # an edit list delays the video
    "mkv": ("matroska", 2, 0, False),
    "mkv-audio-first": ("matroska", 0, 12, True),
}


@pytest.mark.parametrize("case", sorted(MARKER_CASES))
def test_pyav_gives_the_exact_frame_in_every_container_or_nothing(tmp_path, case):
    """Before engine 28 most MPEG-TS positions were refused (the seek landed after them), and
    a video starting after its audio was read from the video's own start: shifted by a
    constant. Every read is now the very frame shown at Kodi's time, or a refusal; never a
    neighbour."""
    fmt, bframes, start_frames, audio = MARKER_CASES[case]
    path = tmp_path / ("film." + {"mpegts": "ts", "mp4": "mp4", "matroska": "mkv"}[fmt])
    first = _marker_video(path, fmt, bframes, start_frames, audio)
    if audio:
        assert first > 0.4  # the case really has the video starting after the container
    checks = []
    for k in (0, 1, 24, 25, 49, 50, 51, 87, 100, 101, 149, 150, 175, 198, 199):
        for offset in (0.0005, 0.02, 0.037):
            checks.append((first + k / MARKER_FPS + offset, k))
        if k:
            checks.append((first + k / MARKER_FPS - 0.003, k - 1))  # just before the cut
    kept = stream_module._Video(str(path))
    try:
        for seconds, expected in checks:
            for read in (lambda: stream_module._frame_with_pyav(str(path), seconds),
                         lambda: stream_module._read_kept(kept, seconds, {})):
                try:
                    got = _marker_index(read())
                except VideoReadError:
                    # Only the last frame may be refused, where TS gives no frame duration.
                    assert expected == MARKER_FRAMES - 1 and seconds > first + expected / MARKER_FPS + 0.001, (seconds, expected)
                    continue
                assert got == expected, (case, seconds)
        for seconds in (first + MARKER_FRAMES / MARKER_FPS + 0.5,) + ((first - 0.1,) if first > 0.2 else ()):
            # After the end, or before the video's first frame: nothing, not the nearest frame.
            with pytest.raises(VideoReadError):
                stream_module._frame_with_pyav(str(path), seconds)
    finally:
        kept.close()


def test_pyav_a_seek_landing_after_the_position_is_tried_further_back(monkeypatch):
    """The first seek lands past the position, the retries a bounded way further back; the
    frame read is the exact one, and a seek that never gets before it is refused."""
    import av

    class LandsLate(_FakeContainer):
        def __init__(self, reach, late=30):
            super().__init__(count=600)
            self.reach, self.late, self.seeks, self.at = reach, late, [], 0

        def seek(self, offset, **_k):
            self.seeks.append(offset / 10)
            # Lands `late` frames after any point later than `reach`, at the start otherwise.
            self.at = 0 if offset / 10 <= self.reach else int(offset + self.late)

        def demux(self, stream):
            return (_FakePacket(p, stream.codec_context, self.log) for p in self.pts if p >= self.at)

    container = LandsLate(reach=8.0)
    monkeypatch.setattr(av, "open", lambda *_a, **_k: container)
    image = stream_module._frame_with_pyav("http://127.0.0.1:1/token/video", 12.0)
    assert image.shape == (24, 32, 3)
    assert container.seeks[:4] == [12.0, 11.0, 10.0, 8.0]
    container = LandsLate(reach=4.0, late=130)  # a keyframe every 10 s
    monkeypatch.setattr(av, "open", lambda *_a, **_k: container)
    assert stream_module._frame_with_pyav("http://127.0.0.1:1/token/video", 14.0).shape == (24, 32, 3)
    assert container.seeks == [14.0, 13.0, 12.0, 10.0, 6.0, 2.0]
    container = LandsLate(reach=-100.0, late=200)
    monkeypatch.setattr(av, "open", lambda *_a, **_k: container)
    with pytest.raises(VideoReadError):
        stream_module._frame_with_pyav("http://127.0.0.1:1/token/video", 20.0)
    assert len(container.seeks) <= 1 + len(stream_module.SEEK_BACK_OFF_SEC)
    assert min(container.seeks) >= 20.0 - max(stream_module.SEEK_BACK_OFF_SEC)


def test_kodi_time_counts_from_the_container_start_unless_far_from_the_video():
    from fractions import Fraction

    video = type("V", (), {})()
    video.stream = type("S", (), {"start_time": 12, "time_base": Fraction(1, 25)})()
    video.container = type("C", (), {"start_time": 0})()
    assert stream_module._origin(video) == 0.0
    video.container.start_time = None
    assert stream_module._origin(video) == pytest.approx(0.48)
    video.container.start_time = -60_000_000  # an outlier timestamp: the video's start stays
    assert stream_module._origin(video) == pytest.approx(0.48)
