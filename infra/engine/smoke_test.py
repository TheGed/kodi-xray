"""Smoke test for a built xray-engine: start it, wait for /health, then recognise a known face.

Needs no secrets (no TMDb token): the cast is sent with the frame. Its one reference photo
and a 720p frame of the same person come from the face_recognition project's examples
(pinned tag; the frame is checked by SHA-256), so the engine's own gallery worker downloads the
reference, embeds it, and must then name the person in the video frame.

    python -I infra/engine/smoke_test.py path/to/xray-engine [--timeout 900]

Standard library only, so it runs on CI runners and on a bare host.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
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
    env = dict(os.environ, XRAY_API_TOKEN=token)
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
        print("smoke test passed")
        return 0
    finally:
        engine.terminate()
        try:
            engine.wait(timeout=30)
        except subprocess.TimeoutExpired:
            engine.kill()


if __name__ == "__main__":
    sys.exit(main())
