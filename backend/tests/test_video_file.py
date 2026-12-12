"""Picture source: Video file (engine-v13). The add-on serves the playing video over HTTP
with Range requests; the engine reads one frame at the paused position from it."""
import http.server
import threading

import numpy as np
import pytest

from xray.api.schemas import VideoXRayRequest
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


def test_frame_at_the_paused_position(served):
    url, _seen = served
    for seconds in (0.0, 2.0, 5.5):
        frame = frame_from_url(url, seconds)
        assert frame.shape == (240, 320, 3)
        assert abs(level(frame) - (20 + 2 * round(seconds * FPS))) < 3  # the right frame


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
        frame_from_url("http://127.0.0.1:1/token/video", 2550.0)


def test_a_seek_that_lands_near_the_position_is_fine(monkeypatch):
    import cv2

    monkeypatch.setattr(cv2, "VideoCapture", lambda *_a: Capture(True, 2_548_000.0))
    assert frame_from_url("http://127.0.0.1:1/token/video", 2550.0).shape == (24, 32, 3)


def test_answers_saved_before_engine_18_are_never_served():
    """The dock's crew photos were saved as faces by add-on 1.0.7 to 1.0.7.3 (CB1): engine 18
    keys its saved answers anew, so every older one is a miss."""
    from xray.recognition import analyzer

    assert analyzer.ANALYZER_VERSION == "7"
