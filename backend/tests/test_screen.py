"""Screenshot mode: frames come from Kodi, media is identified by ids, and
stream URLs (which can carry account tokens) never leak anywhere."""

import base64
import json
import logging
import sqlite3
import sys
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from xray.api.schemas import CastMember, FrameXRayRequest, MediaPayload
from xray.config import Settings
from xray.db import Database
from xray.privacy import media_identity_key, redact_url
from xray.recognition.analyzer import SceneAnalyzer
from xray.recognition.backend import FaceObservation

SECRET = "tb-secret-token-0123456789"
STREAM = f"https://store-042.weur.tb-cdn.earth/dl/abc/Film.mkv?token={SECRET}&user=me#frag"


def screen_settings(tmp_path: Path) -> Settings:
    return Settings.model_validate(
        {"api_token": "x" * 32, "database": {"path": str(tmp_path / "xray.db")}}
    )


# --- redaction -------------------------------------------------------------


def test_redact_url_drops_query_fragment_and_credentials():
    assert redact_url(STREAM) == "https://store-042.weur.tb-cdn.earth/dl/abc/Film.mkv?REDACTED"
    assert SECRET not in redact_url(STREAM)
    assert redact_url("https://user:pw@host/x.mkv") == "https://host/x.mkv"


@pytest.mark.parametrize(
    "value",
    ["nfs://nas/media/Film.mkv", "/storage/videos/Film.mkv", "C:\\Videos\\Film.mkv", ""],
)
def test_redact_url_keeps_plain_paths(value):
    assert redact_url(value) == value


def test_media_payload_never_holds_the_token():
    media = MediaPayload.model_validate({"file": STREAM, "media_type": "movie"})
    assert SECRET not in media.model_dump_json()


# --- identity --------------------------------------------------------------


def movie(**extra):
    return MediaPayload.model_validate(
        {"media_type": "movie", "unique_ids": {"tmdb": "238", "imdb": "tt0068646"}, **extra}
    )


def test_identity_ignores_stream_url_and_token():
    first = movie(file=STREAM)
    second = movie(file="https://other-node.tb-cdn.earth/dl/abc/Film.mkv?token=new")
    assert media_identity_key(first) == media_identity_key(second) == media_identity_key(movie())


def test_identity_separates_episodes():
    base = {"media_type": "episode", "show_unique_ids": {"tmdb": "1396"}, "season": 5}
    e13 = MediaPayload.model_validate({**base, "episode": 13})
    e14 = MediaPayload.model_validate({**base, "episode": 14})
    assert media_identity_key(e13) != media_identity_key(e14)


def test_identity_requires_ids_or_title():
    with pytest.raises(ValueError):
        media_identity_key(MediaPayload.model_validate({}))
    assert media_identity_key(MediaPayload.model_validate({"title": "Home video"}))


def test_settings_without_path_maps_are_valid_in_screen_mode(tmp_path):
    settings = screen_settings(tmp_path)
    assert settings.path_maps == [] and settings.screen.enabled
    with pytest.raises(ValueError):
        Settings.model_validate({"api_token": "x" * 32, "screen": {"enabled": False}})


# --- analysis --------------------------------------------------------------


class FakeRecognizer:
    model_id = "test-model"
    model_version = "1"
    ready = True

    def detect(self, image, min_confidence=None, min_pixels=None):
        return [
            FaceObservation(
                bbox=(100.0, 50.0, 80.0, 100.0),
                landmarks=(),
                detector_confidence=0.9,
                raw=np.zeros(15, dtype=np.float32),
            )
        ]

    def align(self, image, _face):
        return image

    def embed(self, _image):
        return np.asarray([1.0, 0.0], dtype=np.float32)


class FakeMetadata:
    def __init__(self):
        self.calls = 0

    def get_cast(self, _media):
        self.calls += 1
        return []

    def get_crew(self, _media):
        return [{"id": "tmdb:1776", "name": "Francis Ford Coppola", "job": "Director"}]


def seed_actor(database: Database, media_id: int) -> None:
    person = database.upsert_person("tmdb:3084", "Marlon Brando")
    database.set_roles(media_id, person, ["Don Vito Corleone"])
    database.add_embedding(
        person, np.asarray([1.0, 0.0], dtype=np.float32), "test-model", "1", "tmdb", 1.0
    )


def build(tmp_path: Path):
    settings = screen_settings(tmp_path)
    database = Database(settings.database.path)
    database.initialize()
    analyzer = SceneAnalyzer(settings, database, None, None, FakeRecognizer(), FakeMetadata())
    return settings, database, analyzer


def png(width=1920, height=1080) -> bytes:
    import cv2

    ok, encoded = cv2.imencode(".png", np.zeros((height, width, 3), dtype=np.uint8))
    assert ok
    return encoded.tobytes()


def frame_request(**media) -> FrameXRayRequest:
    return FrameXRayRequest.model_validate(
        {
            "client_id": "cb1",
            "media": {"media_type": "movie", "unique_ids": {"tmdb": "238"}, **media},
            "playback": {"position": 600.0},
            "image": base64.b64encode(png()).decode(),
        }
    )


def test_screen_refreshes_pre_upgrade_split_roles_once(tmp_path, monkeypatch):
    from xray.recognition import analyzer as module

    _, db, analyzer = build(tmp_path)
    request = frame_request()
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(db, media_id)
    person = db.upsert_person("tmdb:3084", "Marlon Brando")
    db.set_roles(media_id, person, ["Role, Jr."])
    pixels = png(320, 180)
    with monkeypatch.context() as old:
        old.setattr(module, "ANALYZER_VERSION", "8")
        analyzer.analyze_frame(request, pixels)
        assert analyzer.analyze_frame(request, pixels)["cache_hit"]
    with db.connect() as con:
        con.execute("UPDATE analyses SET response_json = replace(response_json, ?, ?)",
                    ('"Role, Jr."', '"Role", "Jr."'))
    fresh = analyzer.analyze_frame(request, pixels)
    assert not fresh["cache_hit"] and "Role, Jr." in fresh["people"][0]["roles"]
    assert analyzer.analyze_frame(request, pixels)["cache_hit"]


def test_analyze_frame_matches_single_frame_and_downscales(tmp_path):
    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)

    result = analyzer.analyze_frame(request, png())

    assert result["source"] == "screen"
    assert [p["actor"]["name"] for p in result["people"]] == ["Marlon Brando"]
    assert result["people"][0]["roles"] == ["Don Vito Corleone"]
    # 1920 wide screenshot is reduced to the 1280 default decode width.
    assert result["frame"] == {"width": 1280, "height": 720}
    assert result["crew"] == [{"id": "tmdb:1776", "name": "Francis Ford Coppola", "job": "Director"}]
    again = analyzer.analyze_frame(request, png())
    assert again["cache_hit"] is True and again["source"] == "screen"
    assert again["crew"] == result["crew"]
    # Crew survives later metadata upserts of the same title.
    analyzer.register_screen_media(request.media)
    assert database.media_crew(1)[0]["name"] == "Francis Ford Coppola"


def test_token_is_never_written_to_the_database(tmp_path):
    settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    analyzer.analyze_frame(request, png())
    raw = Path(settings.database.path).read_bytes()
    assert SECRET.encode() not in raw
    with sqlite3.connect(settings.database.path) as connection:
        dump = "\n".join(connection.iterdump())
    assert SECRET not in dump and "tb-cdn" not in dump


def test_corrupt_image_is_a_client_error(tmp_path):
    _settings, _database, analyzer = build(tmp_path)
    with pytest.raises(ValueError):
        analyzer.analyze_frame(frame_request(), b"not an image at all")


# --- API -------------------------------------------------------------------


@pytest.fixture()
def client(tmp_path, monkeypatch):
    import xray.api.app as app_module

    settings, database, analyzer = build(tmp_path)

    class Svc:
        pass

    svc = Svc()
    svc.settings = settings
    svc.database = database
    svc.analyzer = analyzer
    svc.recognizer = analyzer.recognizer
    svc.metadata = analyzer.metadata
    svc.metrics = {"requests": 0, "cache_hits": 0, "cache_misses": 0, "errors": 0}
    monkeypatch.setattr(app_module, "services", lambda: svc)
    return TestClient(app_module.app), svc


AUTH = {"Authorization": "Bearer " + "x" * 32}


def test_frame_endpoint_and_session_start_without_file(client, caplog):
    http, svc = client
    caplog.set_level(logging.INFO)
    media = {
        "file": STREAM, "media_type": "movie", "unique_ids": {"tmdb": "238"},
        "cast": [{"name": "Marlon Brando", "roles": ["Vito"]}],
    }
    started = http.post(
        "/api/v1/session/start", headers=AUTH, json={"client_id": "cb1", "media": media}
    )
    assert started.status_code == 202, started.text
    body = {
        "client_id": "cb1",
        "media": media,
        "playback": {"position": 12.0},
        "image": base64.b64encode(png(640, 360)).decode(),
    }
    response = http.post("/api/v1/xray/frame", headers=AUTH, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["source"] == "screen"
    # Session start asks TMDb even when Kodi supplied a cast list.
    assert svc.metadata.calls == 1
    everything = started.text + response.text + caplog.text
    assert SECRET not in everything


@pytest.mark.parametrize("start_cached", [False, True])
def test_session_refresh_keeps_cast_scope_crew_and_series_consistent(client, monkeypatch, start_cached):
    import httpx
    from xray.metadata.providers import CompositeMetadataProvider

    http, svc = client
    payload = {"client_id": "test", "media": {"media_type": "episode", "show": "Fixture",
               "season": 1, "episode": 1, "show_unique_ids": {"tmdb": "1234"}}}
    calls = []
    actor = {"id": 1, "name": "First", "character": "Guest"}
    other = {"id": 2, "name": "Other", "character": "Lead"}
    director = {"id": 3, "name": "Director", "job": "Director"}

    def start(fail=False, empty=False):
        calls.clear()
        provider = CompositeMetadataProvider(Settings.model_validate({
            "api_token": "x" * 32, "tmdb_token": "fixture", "metadata": {"tvmaze_enabled": False}}))
        svc.metadata = svc.analyzer.metadata = provider

        def get(path, *args, **kwargs):
            calls.append(path)
            if path.endswith("/aggregate_credits"):
                if fail and start_cached:
                    raise httpx.ReadTimeout("series timeout")
                return {"cast": [] if empty else [other, actor]}
            assert path.endswith("/episode/1/credits")
            if fail and calls.count(path) == 1:
                raise httpx.ReadTimeout("episode timeout")
            return {"cast": [], "crew": []} if empty else {"cast": [actor], "crew": [director]}

        monkeypatch.setattr(provider.tmdb, "_get", get)
        result = http.post("/api/v1/session/start", headers=AUTH, json=payload)
        assert result.status_code == 202, result.text
        return result.json()

    if start_cached:
        before = start()
        assert before["cast_scope"] == "episode" and before["crew"]
    result = start(fail=True)
    key = result["media_key"]
    assert len([p for p in calls if p.endswith("/episode/1/credits")]) == 1
    assert result["cast_scope"] == ("episode" if start_cached else "show")
    assert result["crew"] == (before["crew"] if start_cached else [])
    cast = http.get(f"/api/v1/media/{key}/cast", headers=AUTH).json()
    assert [p["name"] for p in cast["series"]] == ["Other", "First"]
    assert [p["name"] for p in cast["cast"]] == (["First"] if start_cached else [])
    refreshed = start()
    assert refreshed["cast_scope"] == "episode" and refreshed["crew"]
    assert [p["name"] for p in svc.database.media_cast(key)] == ["First"]
    if start_cached:
        empty = start(empty=True)
        assert empty["cast_scope"] == "show" and empty["crew"] == []


def test_mapped_nfs_session_prepares_episode_and_series_credits(client, tmp_path, monkeypatch):
    from xray.media.paths import SecurePathResolver
    from xray.metadata.providers import KodiMetadataProvider, PersonMetadata

    http, svc = client
    path = tmp_path / "Show.S01E01.mkv"
    path.touch()
    prefix = "nfs://nas/media/"
    svc.settings = Settings.model_validate({
        "api_token": "x" * 32,
        "screen": {"enabled": False},
        "media": {"roots": [tmp_path]},
        "path_maps": [{"kodi_prefix": prefix, "backend_prefix": tmp_path}],
    })
    svc.resolver = SecurePathResolver(svc.settings)
    svc.extractor = SimpleNamespace(probe=lambda _: SimpleNamespace(duration=60.0))
    episode_actor = PersonMetadata("tmdb:11", "Episode Actor", ["Guest"], ["https://example.org/guest.jpg"])
    series_actor = PersonMetadata("tmdb:22", "Series Actor", ["Lead"], ["https://example.org/lead.jpg"])
    monkeypatch.setattr(svc.metadata, "resolve_media", KodiMetadataProvider().resolve_media, raising=False)
    monkeypatch.setattr(svc.metadata, "get_cast", lambda _: [episode_actor])
    monkeypatch.setattr(svc.metadata, "series_cast", lambda _: [series_actor], raising=False)
    monkeypatch.setattr(svc.metadata, "cast_scope", lambda _: "episode", raising=False)
    payload = {"client_id": "cb1", "media": {
        "file": prefix + path.name, "media_type": "episode", "show": "Show", "season": 1, "episode": 1,
    }}

    started = http.post("/api/v1/session/start", headers=AUTH, json=payload)
    assert started.status_code == 202, started.text
    body = started.json()
    media_id = svc.database.media_id(body["media_key"])
    assert body["cast_scope"] == "episode" and body["gallery_queued"] == 1
    assert body["crew"] and svc.database.media_crew(media_id) == svc.metadata.get_crew(None)
    cast = http.get(f"/api/v1/media/{body['media_key']}/cast", headers=AUTH).json()
    assert cast["scope"] == "episode"
    assert [(p["id"], p["roles"]) for p in cast["cast"]] == [("tmdb:11", ["Guest"])]
    assert {p["id"]: p["in_episode"] for p in cast["series"]} == {"tmdb:11": True, "tmdb:22": False}

    saved_crew = svc.database.media_crew(media_id)
    monkeypatch.setattr(svc.metadata, "get_crew", lambda _: [])
    repeated = http.post("/api/v1/session/start", headers=AUTH, json=payload)
    assert repeated.json()["crew"] == body["crew"]
    assert svc.database.media_crew(media_id) == saved_crew

    payload["media"]["file"] = "nfs://nas/other/" + path.name
    rejected = http.post("/api/v1/session/start", headers=AUTH, json=payload)
    assert rejected.status_code == 422
    assert http.get(f"/api/v1/media/{body['media_key']}/cast", headers=AUTH).json() == cast


def test_session_start_reports_the_packaged_server_version_only_on_authentication(client, monkeypatch):
    from xray.api import app as app_module

    http, _ = client
    monkeypatch.setenv("XRAY_DOCKER_ENGINE_RELEASE", "engine-v22")
    app_module.external_engine.cache_clear()
    payload = {"client_id": "cb1", "media": {"title": "Test", "unique_ids": {"tmdb": "238"}}}
    try:
        assert http.post("/api/v1/session/start", json=payload).status_code == 401
        response = http.post("/api/v1/session/start", headers=AUTH, json=payload)
        assert response.status_code == 202
        assert response.json()["external_engine"] == {"version": 22, "distribution": "docker"}
    finally:
        app_module.external_engine.cache_clear()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows runtime reads the installer marker")
def test_windows_runtime_reports_the_version_next_to_the_running_binary(tmp_path, monkeypatch):
    from xray.api import app as app_module

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "xray-engine.exe"))
    monkeypatch.setenv("XRAY_DOCKER_ENGINE_RELEASE", "engine-v99")
    app_module.external_engine.cache_clear()
    try:
        assert app_module.external_engine() is None
        (tmp_path / "server-engine-release.txt").write_text("engine-v22\n", encoding="ascii")
        app_module.external_engine.cache_clear()
        assert app_module.external_engine() == {"version": 22, "distribution": "windows"}
    finally:
        app_module.external_engine.cache_clear()


def test_ping_needs_the_token_and_counts_as_activity(client):
    import xray.api.app as app_module

    http, _svc = client
    app_module.LAST_AUTH[0] = 0.0
    assert http.get("/api/v1/ping").status_code == 401
    assert app_module.LAST_AUTH[0] == 0.0
    response = http.get("/api/v1/ping", headers=AUTH)
    assert response.status_code == 200 and response.json() == {}
    assert app_module.LAST_AUTH[0] > 0.0  # keeps an --idle-exit engine alive


def test_setup_ping_reports_only_authenticated_packaged_identity(client, monkeypatch):
    from xray.api import app as app_module

    http, _ = client
    path = "/api/v1/ping?identity=true"
    monkeypatch.setenv("XRAY_DOCKER_ENGINE_RELEASE", "engine-v25")
    app_module.external_engine.cache_clear()
    try:
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            denied = http.get(path, headers=headers)
            assert denied.status_code == 401 and "external_engine" not in denied.json()
        assert http.get("/api/v1/ping", headers=AUTH).json() == {}
        assert http.get(path, headers=AUTH).json() == {
            "external_engine": {"distribution": "docker", "version": 25}}
        monkeypatch.delenv("XRAY_DOCKER_ENGINE_RELEASE")
        app_module.external_engine.cache_clear()
        assert http.get(path, headers=AUTH).json() == {}
    finally:
        app_module.external_engine.cache_clear()


def test_validation_errors_do_not_echo_input(client):
    http, _svc = client
    body = {"client_id": "", "media": {"file": STREAM}, "playback": {"position": -1}, "image": "x"}
    response = http.post("/api/v1/xray/frame", headers=AUTH, json=body)
    assert response.status_code == 422
    assert SECRET not in response.text and "tb-cdn" not in response.text
    assert all(set(item) == {"loc", "msg"} for item in response.json()["detail"])


def test_frame_endpoint_rejects_bad_base64_and_oversize(client):
    http, svc = client
    body = {"client_id": "cb1", "media": {"title": "x"}, "playback": {"position": 1}}
    bad = http.post("/api/v1/xray/frame", headers=AUTH, json={**body, "image": "%%%%" * 8})
    assert bad.status_code == 422
    svc.settings.screen.max_upload_bytes = 256 * 1024
    big = base64.b64encode(b"\0" * (300 * 1024)).decode()
    assert http.post("/api/v1/xray/frame", headers=AUTH, json={**body, "image": big}).status_code == 413


def test_frame_endpoint_requires_auth(client):
    http, _svc = client
    assert http.post("/api/v1/xray/frame", json={}).status_code == 401


# --- engine-v29: the frame's own bytes (compatibility with the add-on's api.py) ----------


def addon_api():
    """The add-on's own client module (standard library only), as Kodi runs it."""
    import importlib.util

    path = Path(__file__).resolve().parents[2] / "kodi-addon/script.kodi.xray/resources/lib/api.py"
    spec = importlib.util.spec_from_file_location("kodi_xray_addon_api", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def addon_request(path, payload):
    """(path, headers, body) exactly as the add-on would send them."""
    api = addon_api()
    client = api.XRayApi("http://engine.invalid", "x" * 32)
    sent = []

    def request(method, sent_path, body, headers):
        parts = body if isinstance(body, tuple) else (body,)
        sent.append((sent_path, headers, b"".join(parts)))
        return 200, "application/json", b"{}"

    client._request = request
    client.post(path, dict(payload, image=api.FrameImage(payload["image"])))
    return sent[0]


def raw_payload(position=5.0):
    return {"client_id": "cb1", "media": {"media_type": "movie", "unique_ids": {"tmdb": "238"}, "title": "雪"},
            "playback": {"position": position}, "image": np.arange(640 * 360 * 4, dtype=np.uint32)
            .astype(np.uint8).tobytes(), "pixel_format": "bgra", "width": 640, "height": 360, "color": "hdr"}


@pytest.mark.parametrize("addon,engine", [("new", "29"), ("new", "28"), ("old", "29")])
def test_add_on_and_engine_versions_both_ways(client, addon, engine):
    """New add-on + engine 29: raw bytes. New add-on + older engine: the JSON path it gates on (the
    add-on side is in kodi-addon tests). Old add-on + engine 29: the unchanged JSON endpoint."""
    http, svc = client
    raw = addon == "new" and engine == "29"
    path, headers, body = addon_request("/api/v1/xray/frame/raw" if raw else "/api/v1/xray/frame", raw_payload())
    assert path == ("/api/v1/xray/frame/raw" if raw else "/api/v1/xray/frame")
    assert headers["Content-Type"] == ("application/octet-stream" if raw else "application/json")
    if raw:
        assert int(headers["Content-Length"]) == len(body) < 640 * 360 * 4 + 1024  # no Base64
    if addon == "old":
        body = json.dumps(dict(raw_payload(), image=base64.b64encode(raw_payload()["image"]).decode())).encode()
    seen = []
    analyze = svc.analyzer.analyze_frame
    svc.analyzer.analyze_frame = lambda frame, image: seen.append((frame, bytes(image))) or analyze(frame, image)
    response = http.post(path, headers={**AUTH, **{k: v for k, v in headers.items() if k != "Authorization"}},
                         content=body)
    assert response.status_code == 200, response.text
    frame, image = seen[0]
    assert image == raw_payload()["image"]  # byte-identical
    assert (frame.width, frame.height, frame.color, frame.media.title) == (640, 360, "hdr", "雪")


def test_raw_and_json_frames_share_the_picture_identity_and_cache(client):
    http, _svc = client
    answers = []
    for path in ("/api/v1/xray/frame", "/api/v1/xray/frame/raw", "/api/v1/xray/frame"):
        path, headers, body = addon_request(path, raw_payload())
        answers.append(http.post(path, headers={**AUTH, "Content-Type": headers["Content-Type"],
                                                **({"X-Metadata-Length": headers["X-Metadata-Length"]}
                                                   if "X-Metadata-Length" in headers else {})}, content=body).json())
    assert [answer["cache_hit"] for answer in answers] == [False, True, True]
    assert answers[0]["people"] == answers[1]["people"] == answers[2]["people"]
    # A different picture at the same time is never the cached answer.
    payload = raw_payload()
    payload["image"] = bytes(len(payload["image"]))
    path, headers, body = addon_request("/api/v1/xray/frame/raw", payload)
    other = http.post(path, headers={**AUTH, "Content-Type": headers["Content-Type"],
                                     "X-Metadata-Length": headers["X-Metadata-Length"]}, content=body)
    assert other.json()["cache_hit"] is False


def test_no_body_is_kept_without_a_token(client, monkeypatch):
    """FastAPI reads a JSON body whole before its own token check: anyone could fill the memory."""
    import asyncio
    import xray.api.app as app_module

    http, _svc = client
    read, answers, piece = [], [], bytes(1 << 20)  # endless
    monkeypatch.setattr(app_module.Request, "body", lambda _self: pytest.fail("read whole"))
    monkeypatch.setattr(app_module, "DISCARD_SEC", 0.05)
    for path, prefix in (("/api/v1/xray", ""), ("/api/v1/xray/frame", ""), ("/api/v1/xray/frame/raw", ""),
                         ("/proxy/api/v1/session/start", "/proxy"), ("/api/v1/video/open", "gone")):
        for headers in ([], [(b"authorization", b"Bearer wrong")]):
            async def receive():
                if prefix == "gone":  # its device lost its power: nothing more comes
                    await asyncio.sleep(30)
                read.append(path)
                return {"type": "http.request", "body": piece, "more_body": True}

            async def send(message):
                answers.append(message.get("status"))

            asyncio.run(app_module.app({
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
                "path": path, "raw_path": path.encode(), "query_string": b"",
                "root_path": prefix if prefix != "gone" else "", "headers": headers,
                "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 1)}, receive, send))
    assert answers.count(401) == 10 and len(read) == 8 * 25  # dropped piece by piece, up to a limit
    for path in ("/api/v1/health", "/api/v1/health/", "/health"):
        assert http.get(path).status_code == 200  # still open to anyone


def test_raw_frame_keeps_the_checks_of_the_json_frame(client):
    http, svc = client
    path, headers, body = addon_request("/api/v1/xray/frame/raw", raw_payload())
    length = int(headers["X-Metadata-Length"])
    sent = {**AUTH, "Content-Type": "application/octet-stream", "X-Metadata-Length": str(length)}
    assert http.post(path, headers={"X-Metadata-Length": str(length)}, content=body).status_code == 401
    assert http.post(path, headers=AUTH, content=body).status_code == 422  # no metadata length
    bad = http.post(path, headers={**sent, "X-Metadata-Length": str(length - 1)}, content=body)
    assert bad.status_code == 422 and all(set(item) == {"loc", "msg"} for item in bad.json()["detail"])
    assert http.post(path, headers=sent, content=body[:length]).status_code == 422  # no picture
    assert http.post(path, headers=sent, content=body[:-4]).status_code == 422  # size != width x height
    svc.settings.screen.max_upload_bytes = 256 * 1024
    assert http.post(path, headers=sent, content=body).status_code == 413
    svc.settings.screen.max_upload_bytes = 16 * 1024**2
    svc.settings.screen.enabled = False
    assert http.post(path, headers=sent, content=body).status_code == 422
    assert svc.metrics["requests"] == 1  # only the frame with the wrong size reached the analyser


def packed_request(strips, sizes=None, **changes):
    """(headers, body) of an engine-30 frame: PNG strips after the JSON part."""
    payload = {k: v for k, v in dict(raw_payload(), **changes).items() if k != "image"}
    payload["packed"] = sizes or [len(strip) for strip in strips]
    metadata = json.dumps(payload).encode()
    return {**AUTH, "Content-Type": "application/octet-stream", "X-Metadata-Length": str(len(metadata))}, \
        metadata + b"".join(strips)


def png_strips(pixels, rows=(90, 90, 90, 90)):
    frame, strips, top = np.frombuffer(pixels, np.uint8).reshape(360, 640, 4), [], 0
    for count in rows:
        strips.append(cv2.imencode(".png", frame[top:top + count, :, :3])[1].tobytes())
        top += count
    return strips


def opaque(pixels):
    frame = np.frombuffer(pixels, np.uint8).copy()
    frame[3::4] = 255
    return frame.tobytes()


def test_a_packed_frame_is_the_same_picture_as_its_own_bytes(client, monkeypatch):
    from xray.recognition import analyzer

    http, _svc = client
    raw = opaque(raw_payload()["image"])  # Kodi's frames are opaque
    seen = []
    real = analyzer.frame_from_upload
    monkeypatch.setattr(analyzer, "frame_from_upload", lambda data, *rest: seen.append(bytes(data)) or real(data, *rest))
    headers, body = packed_request(png_strips(raw))
    first = http.post("/api/v1/xray/frame/raw", headers=headers, content=body)
    assert first.status_code == 200, first.text
    assert seen == [raw] and first.json()["cache_hit"] is False
    path, sent, plain = addon_request("/api/v1/xray/frame/raw", dict(raw_payload(), image=raw))
    again = http.post(path, headers={**AUTH, "X-Metadata-Length": sent["X-Metadata-Length"]}, content=plain)
    assert again.json()["cache_hit"] is True and again.json()["people"] == first.json()["people"]


def test_the_add_on_packs_what_the_engine_unpacks():
    pytest.importorskip("PIL")
    from xray.recognition.backend import unpack_frame
    import importlib.util

    path = Path(__file__).resolve().parents[2] / "kodi-addon/script.kodi.xray/resources/lib/frame_pack.py"
    spec = importlib.util.spec_from_file_location("kodi_xray_frame_pack", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for width, height in ((640, 360), (33, 7), (16, 4)):
        raw = opaque(np.random.default_rng(1).integers(0, 256, width * height * 4, np.uint8).tobytes())
        strips = module.pack(raw, width, height)
        assert unpack_frame(b"".join(strips), [len(s) for s in strips], width, height, len(raw)) == raw


def test_a_bad_packed_frame_is_refused(client, monkeypatch):
    http, _svc = client
    good = png_strips(raw_payload()["image"])
    huge = bytearray(good[0])
    huge[16:24] = (60000).to_bytes(4, "big") * 2  # claims 60000x60000
    decoded = []
    real = cv2.imdecode
    monkeypatch.setattr(cv2, "imdecode", lambda *a: decoded.append(1) or real(*a))
    for strips, sizes in (([bytes(huge)], None), (good[:3], None), (good + good[:1], None), ([b"x" * 64], None),
                          (good, [len(good[0])]), (good, [0, *map(len, good)]), ([good[0][:40]], None)):
        headers, body = packed_request(strips, sizes)
        assert http.post("/api/v1/xray/frame/raw", headers=headers, content=body).status_code == 422
        if strips[0] == bytes(huge):
            assert not decoded  # refused from its header


def test_a_packed_frame_has_the_size_limit_of_its_own_bytes(client, monkeypatch):
    from xray.recognition import backend

    http, svc = client
    svc.settings.screen.max_upload_bytes = 640 * 360 * 4
    headers, body = packed_request(png_strips(raw_payload()["image"]))
    assert http.post("/api/v1/xray/frame/raw", headers=headers, content=body).status_code == 200
    svc.settings.screen.max_upload_bytes -= 1
    assert http.post("/api/v1/xray/frame/raw", headers=headers, content=body).status_code == 422
    monkeypatch.setattr(backend.np, "empty", lambda *a, **k: pytest.fail("allocated"))
    with pytest.raises(ValueError, match="too large"):
        backend.unpack_frame(b"x" * 64, [64], 7680, 4320, 16 * 1024**2)


@pytest.mark.parametrize("queued", [0, 3])
def test_a_press_asking_for_queued_photos_lifts_the_gallery_pace(client, monkeypatch, queued):
    from xray.gallery import GalleryBuilder

    http, svc = client
    monkeypatch.setattr(GalleryBuilder, "_waited_until", [0.0])
    monkeypatch.setattr(svc.database, "media_id", lambda _key: 1)
    monkeypatch.setattr(svc.database, "gallery_counts", lambda *_a: (2, queued))
    assert http.get("/api/v1/media/{}/gallery".format("a" * 64), headers=AUTH).json()["gallery_queued"] == queued
    assert (GalleryBuilder._waited_until[0] > 0) is bool(queued)


# --- metadata for ids-only items --------------------------------------------


def tmdb_provider(tmp_path, monkeypatch, responses):
    from pydantic import SecretStr

    from xray.metadata.providers import TmdbMetadataProvider

    settings = screen_settings(tmp_path).model_copy(update={"tmdb_token": SecretStr("t" * 32)})
    provider = TmdbMetadataProvider(settings)
    calls = []

    def get(path, params=None):
        calls.append(path)
        return responses[path]

    monkeypatch.setattr(provider, "_get", get)
    return provider, calls


def test_movie_with_only_imdb_id_is_found_on_tmdb(tmp_path, monkeypatch):
    provider, calls = tmdb_provider(
        tmp_path,
        monkeypatch,
        {
            "/find/tt0068646": {"movie_results": [{"id": 238}]},
            "/movie/238/credits": {"cast": [{"id": 3084, "name": "Marlon Brando", "character": "Don Vito Corleone"}]},
        },
    )
    media = MediaPayload.model_validate({"media_type": "movie", "unique_ids": {"imdb": "tt0068646"}})
    cast = provider.get_cast(media)
    assert [person.name for person in cast] == ["Marlon Brando"]
    assert calls == ["/find/tt0068646", "/movie/238/credits"]


def test_pov_episode_uses_show_id_for_episode_credits(tmp_path, monkeypatch):
    provider, calls = tmdb_provider(
        tmp_path,
        monkeypatch,
        {"/tv/1396/season/5/episode/14/credits": {"cast": [], "guest_stars": [{"id": 1, "name": "Guest", "character": "X"}]}},
    )
    media = MediaPayload.model_validate(
        {
            "media_type": "episode", "show": "Breaking Bad", "season": 5, "episode": 14,
            "unique_ids": {"tmdb": "1396"}, "show_unique_ids": {"tmdb": "1396"},
        }
    )
    assert [person.name for person in provider.get_cast(media)] == ["Guest"]
    assert calls == ["/tv/1396/season/5/episode/14/credits"]


def test_crew_lists_directors_first_and_maps_writer_jobs(tmp_path, monkeypatch):
    provider, _calls = tmdb_provider(
        tmp_path,
        monkeypatch,
        {"/movie/238/credits": {"cast": [], "crew": [
            {"id": 3083, "name": "Mario Puzo", "job": "Screenplay"},
            {"id": 3083, "name": "Mario Puzo", "job": "Novel"},
            {"id": 1776, "name": "Francis Ford Coppola", "job": "Director", "profile_path": "/ffc.jpg"},
            {"id": 1776, "name": "Francis Ford Coppola", "job": "Screenplay", "profile_path": "/ffc.jpg"},
            {"id": 9, "name": "Gordon Willis", "job": "Director of Photography"},
        ]}},
    )
    media = MediaPayload.model_validate({"media_type": "movie", "unique_ids": {"tmdb": "238"}})
    crew = provider.get_crew(media)
    assert crew == [
        {"id": "tmdb:1776", "name": "Francis Ford Coppola", "job": "Director",
         "image": "https://image.tmdb.org/t/p/w185/ffc.jpg"},
        {"id": "tmdb:3083", "name": "Mario Puzo", "job": "Writer"},
        {"id": "tmdb:1776", "name": "Francis Ford Coppola", "job": "Writer",
         "image": "https://image.tmdb.org/t/p/w185/ffc.jpg"},
    ]
    # Cast and crew share one credits request.
    provider.get_cast(media)
    assert _calls == ["/movie/238/credits"]


def test_crew_keeps_every_director_and_writer_for_the_pages(tmp_path, monkeypatch):
    """Owner, 2026-12-12: the add-on pages the crew, so the engine no longer cuts it at eight."""
    crew = [{"id": i, "name": "Writer {}".format(i), "job": "Writer"} for i in range(1, 12)]
    crew.append({"id": 99, "name": "The Director", "job": "Director"})
    provider, _calls = tmdb_provider(tmp_path, monkeypatch, {"/movie/7/credits": {"cast": [], "crew": crew}})
    media = MediaPayload.model_validate({"media_type": "movie", "unique_ids": {"tmdb": "7"}})
    found = provider.get_crew(media)
    assert len(found) == 12 and found[0]["name"] == "The Director"


def test_crew_falls_back_to_kodi_names_without_tmdb(tmp_path):
    from xray.metadata.providers import CompositeMetadataProvider

    media = MediaPayload.model_validate(
        {"media_type": "episode", "director": ["Jamie Babbit"], "writer": ["Steve Martin"]}
    )
    crew = CompositeMetadataProvider(screen_settings(tmp_path)).get_crew(media)
    assert crew == [
        {"id": None, "name": "Jamie Babbit", "job": "Director"},
        {"id": None, "name": "Steve Martin", "job": "Writer"},
    ]


def test_raw_bgra_dv_frame_uses_green_luma(tmp_path):
    from xray.recognition.backend import frame_from_upload

    width, height = 64, 32
    raw = np.zeros((height, width, 4), dtype=np.uint8)
    raw[:, :, 0] = 200  # blue: noise / low bits in a DV tunnel
    raw[:, :, 1] = np.tile(np.linspace(0, 120, width, dtype=np.uint8), (height, 1))
    raw[:, :, 2] = 127  # red: chroma
    frame = frame_from_upload(raw.tobytes(), "bgra", width, height, "dv_tunnel")
    assert frame.shape == (height, width, 3)
    assert (frame[:, :, 0] == frame[:, :, 1]).all() and (frame[:, :, 1] == frame[:, :, 2]).all()
    assert frame[:, -1, 1].mean() > frame[:, 0, 1].mean()
    # Detected automatically even when the add-on did not flag it.
    auto = frame_from_upload(raw.tobytes(), "bgra", width, height, "sdr")
    assert (auto == frame).all()
    normal = raw.copy()
    normal[:, :, 2] = np.tile(np.linspace(0, 255, width, dtype=np.uint8), (height, 1))
    sdr = frame_from_upload(normal.tobytes(), "bgra", width, height, "sdr")
    assert (sdr[:, :, 0] == 200).all()
    with pytest.raises(ValueError):
        frame_from_upload(raw.tobytes()[:-4], "bgra", width, height, "sdr")


def test_frame_endpoint_accepts_raw_capture(client):
    http, _svc = client
    raw = np.zeros((360, 640, 4), dtype=np.uint8).tobytes()
    body = {
        "client_id": "cb1",
        "media": {"media_type": "movie", "unique_ids": {"tmdb": "238"}},
        "playback": {"position": 3.0},
        "image": base64.b64encode(raw).decode(),
        "pixel_format": "bgra", "width": 640, "height": 360, "color": "dv_tunnel",
    }
    response = http.post("/api/v1/xray/frame", headers=AUTH, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["source"] == "video"


@pytest.mark.parametrize("aspect,shape", [
    (2.39, (803, 1920)), (4 / 3, (1080, 1440)), (1.78, (1080, 1920)), (None, (1080, 1920)),
])
def test_stretched_surface_frame_is_drawn_back_to_the_display_aspect(aspect, shape):
    """engine-v28: the Surface helper's PixelCopy frame is 1920x1080 whatever the video; a
    circle stretched into an ellipse is round again after the frame is drawn back."""
    import cv2

    from xray.recognition.backend import frame_from_upload

    true_width, true_height = shape[1], shape[0]
    picture = np.zeros((true_height, true_width, 3), np.uint8)
    cv2.circle(picture, (true_width // 2, true_height // 2), 300, (255, 255, 255), -1)
    stretched = cv2.resize(picture, (1920, 1080), interpolation=cv2.INTER_LINEAR)
    raw = np.dstack([stretched, np.full((1080, 1920), 255, np.uint8)])
    frame = frame_from_upload(raw.tobytes(), "bgra", 1920, 1080, "sdr", aspect)
    assert frame.shape[:2] == shape
    rows, cols = np.nonzero(frame[:, :, 0] > 128)
    assert abs((cols.max() - cols.min()) / (rows.max() - rows.min()) - 1.0) < 0.02
    # Another size (RenderCapture already has the video's shape) is never resized.
    small = np.zeros((360, 640, 4), np.uint8)
    assert frame_from_upload(small.tobytes(), "bgra", 640, 360, "sdr", 2.39).shape[:2] == (360, 640)


def test_display_aspect_is_optional_and_a_wrong_one_is_ignored():
    base = {"client_id": "cb1", "media": {}, "playback": {"position": 1.0}, "image": "A" * 16}
    assert FrameXRayRequest.model_validate(base).display_aspect is None
    assert FrameXRayRequest.model_validate({**base, "display_aspect": 2.39}).display_aspect == 2.39
    for wrong in (0.1, 12, "wide", [1], True, False, "nan", "inf", float("nan"), float("inf")):
        assert FrameXRayRequest.model_validate({**base, "display_aspect": wrong}).display_aspect is None


def test_stretched_and_unstretched_readings_never_share_a_cached_answer(tmp_path):
    _settings, database, analyzer = build(tmp_path)
    raw = np.zeros((1080, 1920, 4), np.uint8).tobytes()

    def request(aspect):
        body = {"client_id": "sony", "media": {"media_type": "movie", "unique_ids": {"tmdb": "238"}},
                "playback": {"position": 30.0}, "image": "A" * 16, "pixel_format": "bgra",
                "width": 1920, "height": 1080, "display_aspect": aspect}
        return FrameXRayRequest.model_validate(body)

    media_id, _ = analyzer.register_screen_media(request(None).media)
    seed_actor(database, media_id)
    hits = [analyzer.analyze_frame(request(aspect), raw)["cache_hit"] for aspect in (None, 2.39, 2.39, None, 1.33)]
    assert hits == [False, False, True, False, False]  # one answer kept per window: the latest


def test_media_cast_lists_whole_cast_in_billing_order(client):
    http, _svc = client
    media = {
        "media_type": "movie", "unique_ids": {"tmdb": "238"},
        "cast": [{"name": "Marlon Brando", "roles": ["Vito"]}],
    }
    started = http.post("/api/v1/session/start", headers=AUTH, json={"client_id": "cb1", "media": media})
    key = started.json()["media_key"]
    response = http.get("/api/v1/media/{}/cast".format(key), headers=AUTH)
    assert response.status_code == 200, response.text
    cast = response.json()["cast"]
    assert cast and {"id", "name", "roles", "portrait", "image"} <= set(cast[0])
    assert http.get("/api/v1/media/{}/cast".format("0" * 64), headers=AUTH).status_code == 404
    assert http.get("/api/v1/media/{}/cast".format(key)).status_code == 401


def test_low_score_face_is_returned_as_possible_match(tmp_path):
    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    two_actors(database, media_id, 0.3, 0.1)  # below the 0.48 default threshold, 20 points ahead of the next
    result = analyzer.analyze_frame(request, png())
    assert [p["actor"]["name"] for p in result["people"]] == ["Marlon Brando"]
    assert result["people"][0]["accepted"] is False
    assert result["people"][0]["match_reasons"] == ["low_similarity"]
    assert abs(result["people"][0]["similarity"] - 0.3) < 0.01
    assert result["unknown_faces"] == 0


def test_very_low_score_face_stays_unknown(tmp_path):
    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    person = database.upsert_person("tmdb:3084", "Marlon Brando")
    database.set_roles(media_id, person, ["Don Vito Corleone"])
    database.add_embedding(person, np.asarray([0.1, 0.9949874], dtype=np.float32), "test-model", "1", "t", 1.0)
    result = analyzer.analyze_frame(request, png())
    assert result["people"] == [] and result["unknown_faces"] == 1


def test_small_face_is_only_a_possible_match(tmp_path):
    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)
    # The fake face is 80x100 px; treat anything under 90 px as too small to be sure.
    analyzer.settings.recognition.confident_face_pixels = 90
    result = analyzer.analyze_frame(request, png())
    assert [p["actor"]["name"] for p in result["people"]] == ["Marlon Brando"]
    assert result["people"][0]["accepted"] is False
    assert result["people"][0]["match_reasons"] == ["small_region"]


@pytest.mark.parametrize("best, second, size, expected", [
    (0.5, 0.375, 80, []),  # equal to all three thresholds
    (0.5, 0.4, 80, ["close_candidates"]),
    (0.49999, 0.1, 81, ["small_region", "low_similarity"]),  # rounds to 0.5
    (0.4, 0.38, 81, ["small_region", "low_similarity", "close_candidates"]),
])
def test_match_reasons_follow_unrounded_active_checks(tmp_path, best, second, size, expected):
    from xray.api.schemas import PersonResponse

    settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    two_actors(database, media_id, best, second)
    settings.recognition.match_threshold = 0.5
    settings.recognition.match_margin = 0.125
    settings.recognition.confident_face_pixels = size
    result = analyzer.analyze_frame(request, png())
    person = PersonResponse.model_validate(result["people"][0])
    assert person.match_reasons == expected
    assert person.accepted == (not expected)
    cached = analyzer.analyze_frame(request, png())
    assert cached["cache_hit"]
    assert PersonResponse.model_validate(cached["people"][0]).match_reasons == expected


def test_only_legacy_possible_results_need_a_fresh_analysis(tmp_path):
    settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)
    settings.recognition.confident_face_pixels = 90
    result = analyzer.analyze_frame(request, png())
    del result["people"][0]["match_reasons"]
    analyzer.wait_for_stores()  # the answer is kept after it was sent
    with database.connect() as connection:
        connection.execute("UPDATE analyses SET response_json=?", (json.dumps(result),))
    fresh = analyzer.analyze_frame(request, png())
    assert not fresh["cache_hit"] and fresh["people"][0]["match_reasons"] == ["small_region"]
    assert analyzer.analyze_frame(request, png())["cache_hit"]


def test_no_close_candidates_without_a_runner_up(tmp_path):
    settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    person = database.upsert_person("tmdb:3084", "Marlon Brando")
    database.set_roles(media_id, person, ["Don Vito Corleone"])
    database.add_embedding(person, np.asarray([0.6, 0.8], dtype=np.float32), "test-model", "1", "t", 1.0)
    settings.recognition.match_margin = 1.9
    result = analyzer.analyze_frame(request, png())
    assert result["people"][0]["accepted"] is False
    assert result["people"][0]["match_reasons"] == []
    assert analyzer.analyze_frame(request, png())["cache_hit"]


@pytest.mark.parametrize("short_side, similarity, expected", [
    (32.4, 0.488, ["small_region"]),
    (41.4, 0.55, ["small_region"]),
    (42.4, 0.39, []),
])
def test_both_picture_sources_use_the_same_size_check(tmp_path, monkeypatch, short_side, similarity, expected):
    from xray.api.schemas import VideoXRayRequest
    from xray.media import stream

    settings, database, analyzer = build(tmp_path)
    settings.recognition.match_threshold = 0.36
    settings.recognition.confident_face_pixels = 42
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    two_actors(database, media_id, similarity, 0.1)
    face = replace(analyzer.recognizer.detect(None)[0], bbox=(100.0, 50.0, short_side, 100.0))
    monkeypatch.setattr(analyzer.recognizer, "detect", lambda *a, **kw: [face])
    monkeypatch.setattr(stream, "frame_from_url", lambda *a: np.zeros((360, 640, 3), dtype=np.uint8))
    video = VideoXRayRequest(client_id=request.client_id, media=request.media, playback=request.playback,
                             video_url="http://127.0.0.1:8000/example")
    for result in (analyzer.analyze_frame(request, png()), analyzer.analyze_video(video)):
        assert result["people"][0].get("match_reasons", []) == expected
        assert result["people"][0]["accepted"] == (not expected)


@pytest.mark.parametrize(
    "token, expect_header, expect_query",
    [("0123456789abcdef0123456789abcdef", False, True), ("eyJhbGciOiJIUzI1NiJ9.long.token", True, False)],
)
def test_tmdb_accepts_api_key_or_read_access_token(tmp_path, monkeypatch, token, expect_header, expect_query):
    import httpx

    from xray.metadata import providers

    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("Authorization")
        seen["api_key"] = request.url.params.get("api_key")
        return httpx.Response(200, json={"ok": True})

    real_client = httpx.Client
    monkeypatch.setattr(providers.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    provider = providers.TmdbMetadataProvider(screen_settings(tmp_path))
    provider.token = token
    assert provider._get("/configuration") == {"ok": True}
    assert (seen["auth"] == "Bearer " + token) is expect_header
    assert (seen["api_key"] == token) is expect_query


def two_actors(database, media_id, best, second):
    """Brando at cos=best and Pacino at cos=second against the fake face [1, 0]."""
    for external, name, cos in (("tmdb:3084", "Marlon Brando", best), ("tmdb:1158", "Al Pacino", second)):
        person = database.upsert_person(external, name)
        database.set_roles(media_id, person, [name])
        vector = np.asarray([cos, (1 - cos * cos) ** 0.5], dtype=np.float32)
        database.add_embedding(person, vector, "test-model", "1", "t", 1.0)


@pytest.mark.parametrize("best, second, possible", [
    (0.33, 0.23, True), (0.33, 0.25, False),  # engine 37: 0.33 alone says nothing among 80 people
    (0.40, 0.37, True), (0.28, 0.13, True), (0.28, 0.15, False), (0.26, 0.05, False)])
def test_possible_below_the_threshold_needs_a_clear_lead(tmp_path, best, second, possible):
    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    two_actors(database, media_id, best, second)
    result = analyzer.analyze_frame(request, png())
    assert [p["actor"]["name"] for p in result["people"]] == (["Marlon Brando"] if possible else [])
    assert result["unknown_faces"] == (0 if possible else 1)
    assert len(result["unknown_boxes"]) == result["unknown_faces"]


def test_possible_below_the_threshold_needs_a_second_actor_for_the_margin(tmp_path):
    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    person = database.upsert_person("tmdb:3084", "Marlon Brando")
    database.set_roles(media_id, person, ["Don Vito Corleone"])
    # cos = 0.34: below the threshold; alone in the gallery there is no lead to measure.
    database.add_embedding(person, np.asarray([0.34, (1 - 0.34 ** 2) ** 0.5], dtype=np.float32),
                           "test-model", "1", "t", 1.0)
    result = analyzer.analyze_frame(request, png())
    assert result["people"] == [] and result["unknown_faces"] == 1


class WeakFace(FakeRecognizer):
    def detect(self, image, min_confidence=None, min_pixels=None):
        face = super().detect(image)[0]
        floor = 0.45 if min_confidence is None else min_confidence
        return [replace(face, detector_confidence=0.36)] if 0.36 >= floor else []


def test_unsure_detection_counts_only_as_a_sure_match(tmp_path):
    _settings, database, analyzer = build(tmp_path)
    analyzer.recognizer = WeakFace()
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)  # cos = 1: accepted
    result = analyzer.analyze_frame(request, png())
    assert [p["actor"]["name"] for p in result["people"]] == ["Marlon Brando"]

    _settings, database, analyzer = build(tmp_path / "low")
    analyzer.recognizer = WeakFace()
    media_id, _ = analyzer.register_screen_media(request.media)
    two_actors(database, media_id, 0.33, 0.10)  # would be "possible" on a sure detection
    result = analyzer.analyze_frame(request, png())
    assert result["people"] == [] and result["unknown_faces"] == 0


def test_an_unsure_small_face_is_not_embedded(tmp_path):
    settings, database, analyzer = build(tmp_path)
    embedded = []

    class WeakSmallFace(WeakFace):
        def embed(self, aligned):
            embedded.append(1)
            return super().embed(aligned)

    analyzer.recognizer = WeakSmallFace()
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)  # cos = 1: would be accepted if it were not small
    settings.recognition.confident_face_pixels = 10_000  # every face counts as small
    result = analyzer.analyze_frame(request, png())
    assert result["people"] == [] and result["unknown_faces"] == 0 and embedded == []
    assert not result.get("retry_with_gallery")


class LyingDown(FakeRecognizer):
    """Finds a face only in the frame turned clockwise, as YuNet does with someone lying down."""

    def detect(self, image, min_confidence=None, min_pixels=None):
        height, width = image.shape[:2]
        if height > width:  # turned
            return [replace(super().detect(image)[0], bbox=(100.0, 200.0, 80.0, 100.0))]
        return []


def test_lying_down_face_is_found_in_a_turned_frame(tmp_path):
    _settings, database, analyzer = build(tmp_path)
    analyzer.recognizer = LyingDown()
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)
    result = analyzer.analyze_frame(request, png(640, 360))
    assert [p["actor"]["name"] for p in result["people"]] == ["Marlon Brando"]
    box = result["people"][0]["bbox"]
    # Turned clockwise: x_turned = H - y - h, y_turned = x. Back in the upright frame:
    # x = 200, y = 360 - (100 + 80) = 180, w = 100, h = 80.
    assert (round(box["x"] * 640), round(box["y"] * 360), round(box["w"] * 640), round(box["h"] * 360)) \
        == (200, 180, 100, 80)


class LyingDownOtherWay(FakeRecognizer):
    """Finds the face only in the frame turned counter-clockwise: the frame's marked
    top-left pixel ends up bottom-left there (top-right when turned clockwise)."""

    def detect(self, image, min_confidence=None, min_pixels=None):
        height, width = image.shape[:2]
        if height > width and image[-1, 0].any():
            return [replace(super().detect(image)[0], bbox=(100.0, 200.0, 80.0, 100.0))]
        return []


def test_lying_down_face_is_found_in_a_frame_turned_counter_clockwise(tmp_path):
    import cv2

    _settings, database, analyzer = build(tmp_path)
    analyzer.recognizer = LyingDownOtherWay()
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)
    image = np.zeros((360, 640, 3), dtype=np.uint8)
    image[0, 0] = 255  # marks the top-left corner
    ok, encoded = cv2.imencode(".png", image)
    assert ok
    result = analyzer.analyze_frame(request, encoded.tobytes())
    assert [p["actor"]["name"] for p in result["people"]] == ["Marlon Brando"]
    box = result["people"][0]["bbox"]
    # Turned counter-clockwise: x_turned = y, y_turned = W - x - w. Back in the upright frame:
    # x = 640 - (200 + 100) = 340, y = 100, w = 100, h = 80.
    assert (round(box["x"] * 640), round(box["y"] * 360), round(box["w"] * 640), round(box["h"] * 360)) \
        == (340, 100, 100, 80)


def test_an_unchanged_title_is_not_written_again_at_every_press(tmp_path, monkeypatch):
    _settings, database, analyzer = build(tmp_path)
    writes = []
    upsert = database.upsert_media
    monkeypatch.setattr(database, "upsert_media", lambda *args: writes.append(args[0]) or upsert(*args))
    request = frame_request(file=STREAM, cast=[{"name": "Marlon Brando", "role": "Vito Corleone"}])
    first, key = analyzer.register_screen_media(request.media)
    assert analyzer.register_screen_media(request.media) == (first, key) and len(writes) == 1
    # A changed cast is written; so is a row that disappeared (pruned) meanwhile.
    changed = frame_request(file=STREAM, cast=[{"name": "Al Pacino", "role": "Michael Corleone"}]).media
    analyzer.register_screen_media(changed)
    assert len(writes) == 2
    with database.connect() as connection:
        connection.execute("DELETE FROM media WHERE media_key=?", (key,))
    again, _ = analyzer.register_screen_media(changed)
    assert len(writes) == 3 and database.media_id(key) == again


def test_the_answer_is_kept_after_it_was_sent_and_found_by_the_next_press(tmp_path, monkeypatch):
    import threading

    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)
    release, put = threading.Event(), database.put_analysis
    monkeypatch.setattr(database, "put_analysis", lambda *args, **kw: (release.wait(5), put(*args, **kw)))
    first = analyzer.analyze_frame(request, png())  # returns while its cache write still waits
    assert not first["cache_hit"] and not analyzer._last_store.done()
    threading.Timer(0.2, release.set).start()
    again = analyzer.analyze_frame(request, png())  # waits for the write, then finds it
    assert again["cache_hit"] and again["people"] == first["people"]


def test_an_answer_kept_late_is_dropped_when_the_cast_changed_meanwhile(tmp_path, monkeypatch):
    import threading

    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)
    release, put = threading.Event(), database.put_analysis
    monkeypatch.setattr(database, "put_analysis", lambda *args, **kw: (release.wait(5), put(*args, **kw)))
    first = analyzer.analyze_frame(request, png())
    person = database.upsert_person("tmdb:1158", "Al Pacino")
    database.set_roles(media_id, person, ["Michael Corleone"])  # cached answers are out of date now
    release.set()
    analyzer.wait_for_stores()
    again = analyzer.analyze_frame(request, png())
    assert not first["cache_hit"] and not again["cache_hit"]  # the late write was not kept


def test_coming_back_to_a_title_moves_it_to_the_front_again(tmp_path, monkeypatch):
    _settings, database, analyzer = build(tmp_path)
    writes = []
    upsert = database.upsert_media
    monkeypatch.setattr(database, "upsert_media", lambda *args: writes.append(args[0]) or upsert(*args))
    cast = [{"name": "Marlon Brando", "role": "Vito Corleone"}]
    first = frame_request(file=STREAM, cast=cast).media
    other = frame_request(file=STREAM, unique_ids={"tmdb": "240"}, cast=cast).media
    analyzer.register_screen_media(first)
    analyzer.register_screen_media(first)
    assert len(writes) == 1
    analyzer.register_screen_media(other)
    analyzer.register_screen_media(first)  # back to the first: written again (updated_at)
    assert len(writes) == 3


class NoFaceAnywhere(FakeRecognizer):
    """Finds nothing; records the size of every image it was asked to look at."""

    def __init__(self):
        self.calls = []

    def detect(self, image, min_confidence=None, min_pixels=None):
        self.calls.append((image.shape[:2], min_pixels))
        return []


def test_a_frame_with_no_face_turns_only_at_half_size(tmp_path):
    # Two full-size detections of the turned frame cost ~400 ms on a small server: with no
    # hint of a face at half size they are skipped (the small-face limit is halved too).
    settings, _database, analyzer = build(tmp_path)
    recognizer = analyzer.recognizer = NoFaceAnywhere()
    request = frame_request(file=STREAM)
    result = analyzer.analyze_frame(request, png(640, 360))
    assert result["people"] == [] and result["unknown_faces"] == 0
    half = int(settings.recognition.min_face_pixels * 0.5)
    assert recognizer.calls == [((360, 640), None), ((320, 180), half), ((320, 180), half)]


def test_answer_while_cast_photos_are_queued_says_so_and_is_not_cached(tmp_path):
    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)
    late = database.upsert_person("tmdb:3085", "Al Pacino")
    database.set_roles(media_id, late, ["Michael Corleone"])
    database.enqueue_gallery(media_id, late, ["https://image.tmdb.org/t/p/w185/pacino.jpg"])

    first = analyzer.analyze_frame(request, png())
    assert (first["gallery_ready"], first["gallery_queued"]) == (1, 1)
    again = analyzer.analyze_frame(request, png())
    assert again["cache_hit"] is False  # an incomplete answer is never served from the cache

    with database.connect() as connection:
        connection.execute("UPDATE gallery_jobs SET state='done'")
    done = analyzer.analyze_frame(request, png())
    assert done["gallery_queued"] == 0 and done["cache_hit"] is False
    cached = analyzer.analyze_frame(request, png())
    assert cached["cache_hit"] is True and cached["gallery_queued"] == 0


def test_series_cast_is_recognised_but_not_listed_and_does_not_hold_the_panel(tmp_path):
    from xray.metadata.providers import PersonMetadata

    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, media_key = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)  # this episode's cast: Marlon Brando
    recap = PersonMetadata(external_id="tmdb:5064", name="Meryl Streep", roles=["Miranda"],
                           image_urls=["https://image.tmdb.org/t/p/w185/streep.jpg"])
    again = PersonMetadata(external_id="tmdb:3084", name="Marlon Brando", roles=["Don Vito Corleone"], image_urls=[])
    assert analyzer.sync_series_cast(media_id, [recap, again]) == 1
    # not in All cast, and its photo job does not make the panel wait
    assert [p["name"] for p in database.media_cast(media_key)] == ["Marlon Brando"]
    assert database.gallery_counts(media_id, "test-model", "1") == (1, 0)
    streep = database.upsert_person("tmdb:5064", "Meryl Streep")
    database.add_embedding(streep, np.asarray([0.0, 1.0], dtype=np.float32), "test-model", "1", "tmdb", 1.0)
    gallery = database.gallery_for_media(media_id, "test-model", "1")
    assert {g["name"]: g["series"] for g in gallery} == {"Marlon Brando": False, "Meryl Streep": True}
    # credited in a later episode sync after all: listed again
    database.set_roles(media_id, streep, ["Miranda"])
    assert [p["name"] for p in database.media_cast(media_key)] == ["Marlon Brando", "Meryl Streep"]


def test_cast_endpoint_data_episode_and_whole_series(tmp_path):
    from xray.metadata.providers import PersonMetadata

    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, media_key = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)  # in this episode
    lead = PersonMetadata(external_id="tmdb:5064", name="Meryl Streep", roles=["Miranda"],
                          image_urls=["https://image.tmdb.org/t/p/w185/streep.jpg"])
    brando = PersonMetadata(external_id="tmdb:3084", name="Marlon Brando", roles=["Don Vito Corleone"], image_urls=[])
    analyzer.sync_series_cast(media_id, [lead, brando])  # most episodes first
    database.set_cast_scope(media_id, "episode")
    assert database.cast_scope(media_key) == "episode" and database.cast_scope_by_id(media_id) == "episode"
    series = database.media_cast(media_key, series=True)
    assert [(p["name"], p["in_episode"], p["ready"]) for p in series] == [
        ("Meryl Streep", False, False), ("Marlon Brando", True, True)]
    assert [p["name"] for p in database.media_cast(media_key)] == ["Marlon Brando"]
    assert analyzer.analyze_frame(request, png())["cast_scope"] == "episode"


def test_library_cast_under_kodi_ids_is_matched_to_the_series_by_name(tmp_path):
    from xray.metadata.providers import PersonMetadata

    _settings, database, analyzer = build(tmp_path)
    request = frame_request(file=STREAM)
    media_id, media_key = analyzer.register_screen_media(request.media)
    kodi = database.upsert_person("kodi:abc", "Rebecca Ferguson")
    database.set_roles(media_id, kodi, ["Juliette Nichols"])
    series = [PersonMetadata(external_id="tmdb:933238", name="Rebecca Ferguson", roles=["Juliette"], image_urls=[]),
              PersonMetadata(external_id="tmdb:1", name="Iain Glen", roles=["Pete"], image_urls=["https://x/y.jpg"])]
    # an earlier sync (before names were compared) left her twin in the series list
    twin = database.upsert_person("tmdb:933238", "Rebecca Ferguson")
    database.set_roles(media_id, twin, ["Juliette"], series=True)
    assert analyzer.sync_series_cast(media_id, series) == 1
    whole = database.media_cast(media_key, series=True)
    assert [p["name"] for p in whole] == ["Rebecca Ferguson", "Iain Glen"]
    assert whole[0]["id"] == "kodi:abc" and whole[0]["in_episode"] is True


def test_person_info_endpoint_passes_id_name_and_exclude(client):
    http, svc = client
    seen = []

    class Meta:
        def person_info(self, person_id, name=None, exclude=None):
            seen.append((person_id, name, exclude))
            return None if name == "Nobody" else {"id": person_id or "tmdb:9", "name": name or "X",
                                                  "known_for": []}

    svc.metadata = Meta()
    ok = http.get("/api/v1/people/tmdb:5294/info?exclude=movie:286217,tv:1", headers=AUTH)
    assert ok.status_code == 200 and ok.json()["id"] == "tmdb:5294"
    by_name = http.get("/api/v1/people/-/info?name=Ridley%20Scott", headers=AUTH)
    assert by_name.status_code == 200
    assert http.get("/api/v1/people/-/info?name=Nobody", headers=AUTH).status_code == 404
    assert http.get("/api/v1/people/tmdb:1/info").status_code == 401
    assert seen[0] == ("tmdb:5294", None, {"movie:286217", "tv:1"})
    assert seen[1] == (None, "Ridley Scott", set())
    assert "photos" not in by_name.json()  # in no cast: the add-on shows no Photos tab

    movie = svc.database.upsert_media("k", "x", 0.0, {"media_type": "movie", "title": "Film"})
    person = svc.database.upsert_person("tmdb:9", "X")
    svc.database.set_roles(movie, person, ["Role"])
    svc.database.add_embedding(person, np.ones(3), "m", "1", "https://image.tmdb.org/t/p/w300/a.jpg", 1.0)
    photo = {"kind": "actor", "url": "https://image.tmdb.org/t/p/w300/a.jpg", "used": True, "site": "TMDb"}
    assert http.get("/api/v1/people/-/info?name=X", headers=AUTH).json()["photos"] == [photo]
    svc.metadata.person_info = lambda *_: None  # no TMDb: the saved photos are still told
    assert http.get("/api/v1/people/tmdb:9/info?name=X", headers=AUTH).json() == {"photos": [photo]}


def test_session_start_answers_crew_and_gallery_counts(client):
    """engine-v15: the add-on shows the crew from the X-Ray press on, and asks how far the cast
    photos are without analysing a frame."""
    http, svc = client
    svc.metadata.get_crew = lambda media: [{"id": "tmdb:1", "name": "Francis Ford Coppola", "job": "Director"}]
    media = {"media_type": "movie", "unique_ids": {"tmdb": "238"},
             "cast": [{"name": "Marlon Brando", "roles": ["Vito"]}]}
    started = http.post("/api/v1/session/start", headers=AUTH, json={"client_id": "cb1", "media": media})
    assert started.status_code == 202, started.text
    body = started.json()
    assert body["crew"] == [{"id": "tmdb:1", "name": "Francis Ford Coppola", "job": "Director", "image": None}]
    assert "cast_scope" in body
    gallery = http.get("/api/v1/media/{}/gallery".format(body["media_key"]), headers=AUTH)
    assert gallery.status_code == 200, gallery.text
    assert set(gallery.json()) == {"gallery_ready", "gallery_queued"}
    assert http.get("/api/v1/media/{}/gallery".format("0" * 64), headers=AUTH).status_code == 404
    assert http.get("/api/v1/media/{}/gallery".format(body["media_key"])).status_code == 401


def test_cache_endpoint_reads_and_sets_the_limit_in_mb(client):
    http, svc = client
    got = http.get("/api/v1/cache", headers=AUTH).json()
    assert set(got) == {"limit_mb", "used_mb", "free_mb", "max_mb"}
    put = http.put("/api/v1/cache", headers=AUTH, json={"limit_mb": 30}).json()
    assert put["limit_mb"] == min(30, put["max_mb"])
    assert http.put("/api/v1/cache", headers=AUTH, json={"limit_mb": 5}).status_code == 422
    assert http.get("/api/v1/cache").status_code == 401
    assert http.get("/health").json()["checks"]["cache"] is True


def test_weak_face_can_become_a_match_after_credits(tmp_path):
    from xray.api.schemas import XRayResponse

    _, database, analyzer = build(tmp_path)
    analyzer.recognizer = WeakFace()
    request = frame_request()
    media_id, _ = analyzer.register_screen_media(request.media)
    first = XRayResponse.model_validate(analyzer.analyze_frame(request, png()))
    assert first.retry_with_gallery and not first.people and not first.unknown_faces and not first.unknown_boxes
    seed_actor(database, media_id)
    second = XRayResponse.model_validate(analyzer.analyze_frame(request, png()))
    assert not second.cache_hit and not second.retry_with_gallery and second.people[0].accepted


def test_same_timestamp_different_screen_capture(tmp_path, monkeypatch):
    _, database, analyzer = build(tmp_path)
    request = frame_request()
    media_id, _ = analyzer.register_screen_media(request.media)
    seed_actor(database, media_id)
    assert analyzer.analyze_frame(request, png())["people"]
    monkeypatch.setattr(analyzer, "_frame_faces", lambda frame: [])
    result = analyzer.analyze_frame(request, png(1280, 720))
    assert not result["cache_hit"] and not result["people"] and not result.get("retry_with_gallery")
    cached = analyzer.analyze_frame(request, png(1280, 720))
    assert cached["cache_hit"] and not any(k.startswith("_") for k in cached)


def test_session_skips_conflicting_alias_but_keeps_both_people_and_later_credits(client, monkeypatch):
    from xray.metadata.providers import KodiMetadataProvider, PersonMetadata

    http, svc = client
    database = svc.database
    media = {"media_type": "movie", "unique_ids": {"tmdb": "238"},
             "cast": [{"name": "Actor One", "roles": ["Sonny"]}]}
    kodi = KodiMetadataProvider().get_cast(MediaPayload.model_validate(media))[0]
    known = database.upsert_person("tmdb:810", "Actor One")
    elsewhere = database.upsert_media("other", "kodi-screen", 0, {"media_type": "movie", "unique_ids": {"tmdb": "9"}})
    database.set_roles(elsewhere, database.upsert_person(kodi.external_id, "Actor One"), ["Somebody"])  # maybe a namesake
    conflict = PersonMetadata("tmdb:810", "Actor One", ["Other"], external_aliases=[kodi.external_id])
    following = PersonMetadata("tmdb:811", "Actor Two", ["Guest"])
    monkeypatch.setattr(svc.metadata, "get_cast", lambda _: [conflict, following])
    for _ in range(2):
        response = http.post("/api/v1/session/start", headers=AUTH, json={"client_id": "test", "media": media})
        assert response.status_code == 202
    assert database.person_external_ids(known) == ["tmdb:810"]
    assert database.upsert_person(kodi.external_id, "Actor One") != known
    media_id = database.media_id(response.json()["media_key"])
    with database.connect() as db:
        roles = db.execute("SELECT p.name,r.role FROM roles r JOIN people p ON p.id=r.person_id "
                           "WHERE r.media_id=? ORDER BY p.name", (media_id,)).fetchall()
    assert [tuple(row) for row in roles] == [("Actor One", "Sonny"), ("Actor Two", "Guest")]


@pytest.mark.parametrize("before", [None, "this", "same show"])
def test_a_name_only_kodi_gave_joins_the_actor_known_from_another_title(tmp_path, before):
    """James Caan had five photos from one movie and a single one in the next, and Kodi's photo came again."""
    from xray.metadata.providers import KodiMetadataProvider, PersonMetadata

    _, database, analyzer = build(tmp_path)
    show = {"media_type": "episode", "show_unique_ids": {"imdb": "tt1"}}
    first, other, media = (database.upsert_media(key, "kodi-screen", 0, data) for key, data in (
        ("movie", {"media_type": "movie", "unique_ids": {"tmdb": "238"}}), ("e1", show), ("e2", show)))
    known = database.upsert_person("tmdb:3085", "James Caan")
    database.set_roles(first, known, ["Sonny Corleone"])
    photo = "https://image.tmdb.org/t/p/{}/{}.jpg"
    for name in "ab":
        database.add_embedding(known, np.ones(128), "m", "1", photo.format("w300", name), 1.0)
    member = CastMember(name="James Caan", roles=["Sonny"], image_urls=[photo.format("original", "a")])
    kodi = KodiMetadataProvider._person(member)
    if before:
        person = database.upsert_person(kodi.external_id, "James Caan")
        database.set_roles(media if before == "this" else other, person, ["Sonny"])
        database.add_embedding(person, np.ones(128), "m", "1", photo.format("original", "a"), 1.0)
        database.add_embedding(person, np.ones(128), "m", "1", photo.format("original", "c"), 1.0)
    analyzer._sync_cast(media, [member])
    claim = database.claim_gallery_job()  # the worker already fetches Kodi's photo
    analyzer.sync_metadata_cast(media, [PersonMetadata(
        "tmdb:3085", "James Caan", ["Sonny Corleone"], [photo.format("w300", "a")], external_aliases=[kodi.external_id])])
    database.finish_gallery_job(claim["id"], claim=claim)
    assert database.person_external_ids(known) == sorted([kodi.external_id, "tmdb:3085"])
    faces = {row["person_id"] for row in database.gallery_for_media(media, "m", "1")}
    assert faces == {known}  # one person, with the photos known from the movie
    names = sorted(source.rsplit("/", 1)[-1] for source in database.embedding_sources(known, "m", "1"))
    assert names == (["a.jpg", "b.jpg", "c.jpg"] if before else ["a.jpg", "b.jpg"])
    assert [row["id"] for row in database.media_cast("e2")] == ["tmdb:3085"]
    analyzer._sync_cast(media, [member])  # opened again
    assert [row["id"] for row in database.media_cast("e2")] == ["tmdb:3085"]
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 1
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_two_records_an_accent_made_of_one_actor_become_one(tmp_path):
    """Databases before engine 37 hold both: without the join the new, common entry was skipped as ambiguous."""
    from xray.metadata.providers import PersonMetadata

    _, database, analyzer = build(tmp_path)
    old, new = (database.upsert_media(key, "kodi-screen", 0, {"media_type": "episode", "show_unique_ids": {"imdb": show}})
                for key, show in (("e1", "tt1"), ("e2", "tt2")))
    first = database.upsert_person("kodi:a", "Ismael Cruz Cordova", ["tmdb:1100144"])
    twin = database.upsert_person("tvmaze:20431", "Ismael Cruz C\u00f3rdova")
    for person, photo in ((first, "a"), (twin, "b")):
        database.set_roles(old, person, ["Arondir"])
        database.add_embedding(person, np.ones(128), "m", "1", f"https://x/{photo}.jpg", 1.0)
    analyzer.sync_metadata_cast(new, [PersonMetadata("tmdb:1100144", "Ismael Cruz Cordova", ["Arondir"],
                                                     external_aliases=["tvmaze:20431"])])
    assert {row["person_id"] for media in (old, new) for row in database.gallery_for_media(media, "m", "1")} == {first}
    assert len(database.embedding_sources(first, "m", "1")) == 2 and len(database.media_cast("e2")) == 1
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM people").fetchone()[0] == 1
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("known, both, joined", [
    ("tmdb:1", True, True), ("tmdb:1", False, False), ("tvmaze:1", True, True), ("kodi:9", True, False)])
def test_a_kodi_twin_of_other_titles_joins_only_where_the_actor_is_known_too(tmp_path, known, both, joined):
    _, database, _ = build(tmp_path)
    first, media = (database.upsert_media(key, "kodi-screen", 0, {"media_type": "movie", "unique_ids": {"tmdb": key}})
                    for key in ("1", "2"))
    actor, twin = database.upsert_person(known, "Zo\u00eb Smith"), database.upsert_person("kodi:1", "Zoe Smith")
    for title, people in ((first, (actor, twin) if both else (twin,)), (media, (actor, twin))):
        for person in people:
            database.set_roles(title, person, ["Ann"])
    with database.connect() as db:
        assert database.join_kodi_credit(media, known, ["kodi:1"], connection=db) is joined
    assert len(database.media_cast("2")) == (1 if joined else 2)


def test_joining_a_kodi_name_keeps_the_episodes_own_credit_and_the_photo_already_read(tmp_path):
    _, database, _ = build(tmp_path)
    media = database.upsert_media("e1", "kodi-screen", 0, {"media_type": "episode", "show_unique_ids": {"imdb": "tt1"}})
    known, kodi = database.upsert_person("tmdb:1", "John Smith"), database.upsert_person("kodi:1", "J. Smith")
    database.set_roles(media, known, ["Sheriff"], series=True)
    database.set_roles(media, kodi, ["Sheriff"])
    with database.connect() as db:
        db.executemany("INSERT INTO role_photos(title,person_id,source,state,vector,updated_at) VALUES('t',?,'s',?,?,0)",
                       [(known, "queued", None), (kodi, "done", b"face")])
        db.commit()
        assert database.join_kodi_credit(media, "tmdb:1", ["kodi:1"], connection=db)
        assert [tuple(row) for row in db.execute("SELECT person_id,role,series FROM roles")] == [(known, "Sheriff", 0)]
        assert [tuple(row) for row in db.execute("SELECT person_id,state,vector FROM role_photos")] == [(known, "done", b"face")]


def test_kodi_cast_reuses_one_connection_and_preserves_roles_cache_and_gallery(tmp_path, monkeypatch):
    _, database, analyzer = build(tmp_path)
    media_id = database.upsert_media("key", "kodi-screen", 0, {})
    person_id = database.upsert_person("kodi:1", "Actor One")
    database.set_roles(media_id, person_id, ["Role, Jr."], series=True)
    database.enqueue_gallery(media_id, person_id, ["https://images.example/old.jpg"])
    claim = database.claim_gallery_job()
    cached = {"people": []}
    database.put_analysis(media_id, 12.5, 25, "model", cached, 1)
    new_urls = ["https://images.example/new.jpg"]
    cast = [CastMember(id="kodi:1", name="Actor One", roles=["Role, Jr."], image_urls=new_urls),
            CastMember(id="kodi:2", name="Actor Two")]

    connections = []
    original_connect = database.connect

    @contextmanager
    def count_connections():
        with original_connect() as connection:
            connections.append(connection)
            yield connection

    with monkeypatch.context() as patch:
        patch.setattr(database, "connect", count_connections)
        analyzer._sync_cast(media_id, [])
        assert not connections
        analyzer._sync_cast(media_id, cast)
        assert len(connections) == 1
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connections[0].execute("SELECT 1")

    assert database.get_cached(media_id, 25, "model") is None
    assert [(row["id"], row["roles"]) for row in database.media_cast("key")] == [
        ("kodi:1", ["Role, Jr."]), ("kodi:2", []),
    ]
    with database.connect() as connection:
        jobs = connection.execute("SELECT claim_id,state,attempts,urls_json FROM gallery_jobs").fetchall()
    assert [tuple(job) for job in jobs] == [(claim["lease_id"], "running", 1, json.dumps(new_urls))]
    database.put_analysis(media_id, 12.5, 25, "model", cached, 1)
    analyzer._sync_cast(media_id, cast)
    assert database.get_cached(media_id, 25, "model") == cached


def test_kodi_cast_rolls_back_conflict_before_next_credit(tmp_path, monkeypatch):
    from xray.metadata.providers import KodiMetadataProvider

    _, database, analyzer = build(tmp_path)
    media_id = database.upsert_media("key", "kodi-screen", 0, {})
    conflicting = database.upsert_person("kodi:conflict", "Kodi name")
    separate = database.upsert_person("tmdb:1", "TMDb name")
    cast = [CastMember(id="kodi:first", name="First", roles=["Lead"],
                       image_urls=["https://images.example/first.jpg"]),
            CastMember(id="kodi:conflict", name="Conflict", roles=["Wrong"]),
            CastMember(id="kodi:last", name="Last", roles=["Guest"])]

    statements = []
    original_connect = database.connect

    @contextmanager
    def trace_connection():
        with original_connect() as connection:
            connection.set_trace_callback(statements.append)
            yield connection

    original_person = KodiMetadataProvider._person

    def person(member):
        if member is not cast[0]:
            # A separate writer can take the lock after a valid actor and after a conflict.
            with closing(sqlite3.connect(database.path, timeout=0)) as writer:
                writer.execute("BEGIN IMMEDIATE")
                writer.rollback()
        credit = original_person(member)
        if member is cast[1]:
            return replace(credit, external_aliases=["tmdb:1"])
        return credit

    with monkeypatch.context() as patch:
        patch.setattr(database, "connect", trace_connection)
        patch.setattr(KodiMetadataProvider, "_person", staticmethod(person))
        analyzer._sync_cast(media_id, cast)

    assert [sql.strip() for sql in statements if sql.startswith(("BEGIN", "COMMIT", "ROLLBACK"))] == [
        "BEGIN IMMEDIATE", "COMMIT", "BEGIN", "COMMIT", "BEGIN", "COMMIT",
        "BEGIN IMMEDIATE", "ROLLBACK",
        "BEGIN IMMEDIATE", "COMMIT", "BEGIN", "COMMIT",
    ]
    assert database.person_external_ids(conflicting) == ["kodi:conflict"]
    assert database.person_external_ids(separate) == ["tmdb:1"]
    assert [(row["id"], row["roles"]) for row in database.media_cast("key")] == [
        ("kodi:first", ["Lead"]), ("kodi:last", ["Guest"]),
    ]


def test_server_cutover_rejects_shared_keys_and_revokes_one_device(client, tmp_path, monkeypatch):
    from xray.api.app import app
    from xray.server_auth import AdminPasswordStore, DeviceGrants
    from xray.config.settings import load_settings

    http, svc = client
    config = tmp_path / "server.yaml"
    config.write_text("api_token: stale-configuration-key\nscreen: {enabled: true}\n")
    monkeypatch.setenv("XRAY_CONFIG", str(config))
    monkeypatch.setenv("XRAY_API_TOKEN", "x" * 32)
    monkeypatch.setenv("XRAY_TMDB_TOKEN", "saved-preference")
    load_settings.cache_clear()
    try:
        saved = load_settings()
        assert saved.api_token is None and saved.tmdb_token.get_secret_value() == "saved-preference"
    finally:
        load_settings.cache_clear()
    svc.settings.api_token = None
    directory = svc.settings.database.path.parent
    authority = AdminPasswordStore(directory)
    grants = DeviceGrants(directory)
    secure = TestClient(app, base_url="https://testserver")
    endpoint = "/api/v1/ping"
    assert secure.get(endpoint, headers=AUTH).status_code == 401
    session = authority.create_initial_password("synthetic test phrase")
    a = grants.issue(session)
    b = grants.issue(session)
    header = lambda key: {"Authorization": "Bearer " + key}
    assert secure.get(endpoint, headers=AUTH).status_code == 401
    assert http.get(endpoint, headers=header(a)).status_code == 401
    activity = directory / "device-activity"
    assert not activity.exists()
    assert secure.get(endpoint, headers=header(a)).status_code == 200
    if sys.platform == "win32":
        marker = activity / grants._identifier(a)
        assert list(activity.iterdir()) == [marker] and marker.read_bytes() == b""
    else:
        assert not activity.exists()
    authority.reset_password("second synthetic test phrase")
    assert not authority.is_current_session(session)
    assert secure.get(endpoint, headers=header(a)).status_code == 200
    grants.revoke(grants._identifier(a))
    assert secure.get(endpoint, headers=header(a)).status_code == 401
    assert not (activity / grants._identifier(a)).exists()
    assert secure.get(endpoint, headers=header(b)).status_code == 200
