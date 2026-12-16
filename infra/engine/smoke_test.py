"""Smoke test for a built xray-engine: start it, wait for /health, then recognise a known face.

Needs no secrets (no TMDb token): the cast is sent with the frame. Its one reference photo
and a 720p frame of the same person come from the face_recognition project's examples
(pinned tag; the frame is checked by SHA-256), so the engine's own gallery worker downloads the
reference, embeds it, and must then name the person in the video frame. Then the same
frame is served as a short MJPEG AVI over HTTP (Picture source: Video file), and the engine
must read the frame from it with its PyAV and name the person again. Last, the server's
on-demand mode (engine 20) must sleep and wake twice.

    python -I infra/engine/smoke_test.py path/to/xray-engine [--timeout 900]

Standard library only, so it runs on CI runners and on a bare host.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import os
import secrets
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

EXAMPLES = "https://raw.githubusercontent.com/ageitgey/face_recognition/v1.2.2/examples/"
REFERENCE_URL = EXAMPLES + "obama.jpg"
FRAME_URL = EXAMPLES + "obama-720p.jpg"
FRAME_SHA256 = "4a95b996710ae9cb39971f9ee9001b670c7ab7babe53d39f10483da1d6b31453"
PERSON = "Smoke Test Person"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def call(url: str, token: str = "", body: dict | None = None, timeout: float = 600) -> dict:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def jpeg_size(jpeg: bytes) -> tuple[int, int]:
    """Width and height from a JPEG's start-of-frame marker."""
    at = 2
    while at < len(jpeg):
        marker, length = jpeg[at + 1], struct.unpack(">H", jpeg[at + 2:at + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2):
            height, width = struct.unpack(">HH", jpeg[at + 5:at + 9])
            return width, height
        at += 2 + length
    raise ValueError("no frame size in the JPEG")


def mjpeg_avi(jpeg: bytes, frames: int, fps: int) -> bytes:
    """An AVI of `frames` copies of one JPEG (MJPEG, every frame a keyframe, with an index)."""
    width, height = jpeg_size(jpeg)

    def chunk(fourcc: bytes, data: bytes) -> bytes:
        return fourcc + struct.pack("<I", len(data)) + data + (b"\0" if len(data) % 2 else b"")

    def riff_list(kind: bytes, fourcc: bytes, data: bytes) -> bytes:
        return kind + struct.pack("<I", len(data) + 4) + fourcc + data

    avih = struct.pack("<10I16x", 1000000 // fps, 0, 0, 0x10, frames, 0, 1, len(jpeg), width, height)
    strh = b"vidsMJPG" + struct.pack("<IHHIIIIIIiI4h", 0, 0, 0, 0, 1, fps, 0, frames, len(jpeg), -1, 0,
                                     0, 0, width, height)
    strf = struct.pack("<IiiHH4sIiiII", 40, width, height, 1, 24, b"MJPG", width * height * 3, 0, 0, 0, 0)
    header = riff_list(b"LIST", b"hdrl", chunk(b"avih", avih)
                       + riff_list(b"LIST", b"strl", chunk(b"strh", strh) + chunk(b"strf", strf)))
    frame = chunk(b"00dc", jpeg)
    movi = riff_list(b"LIST", b"movi", frame * frames)
    index = b"".join(b"00dc" + struct.pack("<III", 0x10, 4 + n * len(frame), len(jpeg)) for n in range(frames))
    return riff_list(b"RIFF", b"AVI ", header + movi + chunk(b"idx1", index))


def serve(data: bytes) -> http.server.ThreadingHTTPServer:
    """The add-on's file server in miniature: GET with Range on one path."""
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.path != "/smoke/video.avi":
                self.send_error(404)
                return
            start = 0
            if (self.headers.get("Range") or "").startswith("bytes="):
                start = int(self.headers["Range"][6:].split("-")[0] or 0)
                self.send_response(206)
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, len(data) - 1, len(data)))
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
    return server


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("engine", help="the xray-engine executable")
    parser.add_argument("--timeout", type=float, default=300, help="seconds for each wait (raise it under emulation)")
    args = parser.parse_args()

    image = urllib.request.urlopen(FRAME_URL, timeout=60).read()
    if hashlib.sha256(image).hexdigest() != FRAME_SHA256:
        print("test image changed upstream", file=sys.stderr)
        return 1
    token = secrets.token_hex(16)
    port = free_port()
    base = "http://127.0.0.1:%d" % port
    data_dir = tempfile.mkdtemp(prefix="xray-smoke-")
    env = dict(os.environ, XRAY_INTERNAL_KEY=token)
    env.pop("XRAY_TMDB_TOKEN", None)
    engine = subprocess.Popen([os.path.abspath(args.engine), "--data-dir", data_dir, "--port", str(port)], env=env)
    try:
        deadline = time.monotonic() + args.timeout
        health = None
        while time.monotonic() < deadline:
            if engine.poll() is not None:
                print("engine exited with code %s" % engine.returncode, file=sys.stderr)
                return 1
            try:
                health = call(base + "/health", timeout=10)
                if health["checks"]["model"]["ready"]:
                    break
            except (OSError, urllib.error.URLError, ValueError):
                pass
            time.sleep(2)
        else:
            print("no healthy engine in time: %s" % health, file=sys.stderr)
            return 1
        print("health:", json.dumps(health["checks"]["model"]), "version", health["version"])

        request = {
            "client_id": "smoke-test",
            "media": {"media_type": "video", "title": "X-Ray smoke test",
                      "cast": [{"id": "smoke-1", "name": PERSON, "roles": ["Himself"],
                                "image_urls": [REFERENCE_URL]}]},
            "playback": {"position": 1.0},
            "image": base64.b64encode(image).decode(),
        }
        deadline = time.monotonic() + args.timeout
        while True:
            started = time.monotonic()
            result = call(base + "/api/v1/xray/frame", token, request, timeout=args.timeout)
            # Only accepted matches count; a weak one is shown as "possible" in the panel.
            names = [person["actor"]["name"] for person in result["people"] if person["accepted"]]
            print("frame: people=%s unknown=%s queued=%s took %.1fs" % (
                names, result["unknown_faces"], result["gallery_queued"], time.monotonic() - started))
            if not result["gallery_queued"] or time.monotonic() > deadline:
                break
            time.sleep(3)
        if PERSON not in names:
            print("the known face was not recognised", file=sys.stderr)
            return 1

        # Picture source: Video file, through the engine's PyAV and FFmpeg.
        server = serve(mjpeg_avi(image, frames=30, fps=10))
        try:
            video = dict(request, playback={"position": 2.0},
                         video_url="http://127.0.0.1:%d/smoke/video.avi" % server.server_address[1])
            del video["image"]
            started = time.monotonic()
            result = call(base + "/api/v1/xray/video", token, video, timeout=args.timeout)
        finally:
            server.shutdown()
            server.server_close()
        names = [person["actor"]["name"] for person in result["people"] if person["accepted"]]
        print("video: people=%s source=%s frame=%s took %.1fs" % (
            names, result.get("source"), result.get("frame"), time.monotonic() - started))
        if result.get("source") != "file" or PERSON not in names:
            print("the known face was not recognised in the video file", file=sys.stderr)
            return 1
    finally:
        engine.terminate()
        try:
            engine.wait(timeout=30)
        except subprocess.TimeoutExpired:
            engine.kill()
    if not on_demand(args, env, data_dir, token):
        return 1
    print("smoke test passed")
    return 0


def on_demand(args, env: dict, data_dir: str, token: str) -> bool:
    """Engine 20 servers: only a small listener while idle. Two sleeps and two wakes (on Windows
    the second wake is the one that once failed), each answered by the woken engine."""
    port = free_port()
    base = "http://127.0.0.1:%d" % port
    log = os.path.join(data_dir, "on-demand.log")
    listener = subprocess.Popen([os.path.abspath(args.engine), "--data-dir", data_dir, "--port", str(port),
                                 "--on-demand", "6", "--log-file", log], env=env)
    try:
        time.sleep(2)
        for wake in (1, 2):
            started = time.monotonic()
            call(base + "/api/v1/ping", token, timeout=args.timeout)
            print("on demand: wake %d answered in %.1fs" % (wake, time.monotonic() - started))
            deadline = time.monotonic() + 60
            while "engine stopped after" not in open(log, encoding="utf-8").read().split("engine started")[-1]:
                if time.monotonic() > deadline or listener.poll() is not None:
                    print("the engine did not go to sleep:\n" + open(log, encoding="utf-8").read(), file=sys.stderr)
                    return False
                time.sleep(1)
        return True
    except (OSError, urllib.error.URLError, ValueError) as exc:
        print("on demand failed: %r\n%s" % (exc, open(log, encoding="utf-8").read() if os.path.exists(log) else ""),
              file=sys.stderr)
        return False
    finally:
        listener.terminate()
        try:
            listener.wait(timeout=30)
        except subprocess.TimeoutExpired:
            listener.kill()


if __name__ == "__main__":
    sys.exit(main())
